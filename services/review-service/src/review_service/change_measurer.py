"""Asking the orchestrator what changed, and what the change looks like.

`domain.run` needs two facts before it can review a branch — WHICH files
changed, and WHAT the hunks are for the ones worth reading — and neither can be
answered here: the tree lives in the orchestrator's material root, behind a
clone this service does not stand up. So both questions go out as Temporal
workflows, and everything transport-shaped lives in this file so the domain can
be exercised at full fidelity with no Temporal server anywhere near it.

## Two roads, deliberately, and never one call with a flag

`ReviewChangeWorkflow` answers the file list; `ReviewHunksWorkflow` answers the
hunks for a NAMED subset of it. They are separate RPCs rather than one call with
a `want_hunks` flag because the name of a workflow is never unset: a flag that
defaults wrong reads the whole change into one payload, and Temporal refuses a
payload over 2 MiB — measured, with the probes, in
`ai_council_shared.workflows.review_change`.

The split is also what makes the second ask CHEAP: the run fetches hunks only
for the groups whose replies produced findings, so a review that finds nothing
never reads a single hunk.

## Why review-service starts these itself

Same reasoning as `group_judge`, and the same precedent
(`graph_service.apoc_export.TemporalApocExportTrigger`): the orchestrator owns
the workflow, not every caller of one. Both are started BY NAME — review-service
does not import the orchestrator package and the orchestrator does not import
this one. What crosses is a shared dataclass and a string.

## What this class does NOT do

It does not judge the answer. An addressless ask, a tree that cannot be read, a
change too large to carry — each comes back as a `reason` on a measurement, and
deciding what a reason MEANS for a run belongs to the caller that has to report
it to a person. This class only guarantees that a reason is what arrives, never
an exception: `run_review` composes and stores after these calls return, so an
exception here would discard whatever else the run had already established.

It also does not retry. The workflow retries its own activity, and a second
dispatch from here would land on the same derived id and be refused as a
duplicate — which is the correct behaviour, and not a retry.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Final, Generic, Protocol, TypeVar

from ai_council_shared.agent_budgets import review_measure_budget_seconds
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.review_change import (
    REVIEW_HUNKS_ANSWER_CAP_BYTES,
    ReviewChangeInput,
    ReviewChangeMeasurement,
    ReviewHunksInput,
    ReviewHunksMeasurement,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from temporalio.client import Client, WorkflowFailureError, WorkflowHandle
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.exceptions import WorkflowAlreadyStartedError

from review_service.domain.anchoring import Hunk
from review_service.domain.run import HunkReading
from review_service.domain.unit_identity import DiffFile
from review_service.temporal_walls import result_refused, start_refused_at

logger = logging.getLogger(__name__)

#: The measurement `_ask` was told to decode. It travels as a type var rather
#: than as `object` so the caller's `isinstance(answer, str)` narrows to the
#: measurement itself; with `object` the narrowing leaves `object`, and each
#: caller would have to cast — which is the same as not typing it at all.
_Measurement = TypeVar("_Measurement")

#: Started by NAME — no compile-time coupling in either direction.
CHANGE_WORKFLOW_NAME = "ReviewChangeWorkflow"
HUNKS_WORKFLOW_NAME = "ReviewHunksWorkflow"

#: The heaviest file list one hunks read is SENT with, weighed as Temporal carries it. The
#: answer is bounded by its doer (`REVIEW_HUNKS_ANSWER_CAP_BYTES`); the question is bounded here,
#: because a request naming every file of a large change is itself a message: 2 700 files weigh
#: ~0.3 MB, and a change ten times that would cross the 2 MiB start wall before git was asked.
HUNKS_REQUEST_CAP_BYTES: Final[int] = 512 * 1024

#: How long a dispatch waits to learn whether a WORKER took the workflow.
#:
#: A SECOND ceiling, over a different event, and it cannot be derived from the
#: first. `review_measure_budget_seconds()` answers "has the measurement
#: finished" (1383 s); this one answers "did anyone pick it up", and no argument
#: turns one into the other — a run refused in the first second would otherwise
#: read as "Reviewing…" for twenty-three minutes.
#:
#: The number is measured, not chosen. Against a name no worker registers, on
#: the live stand 2026-09-09:
#:
#:     t= 0.00  attempt=1  history=2      dispatched, nobody has looked
#:     t= 0.51  attempt=2  history=4      a worker looked, and refused
#:     t=10.07  attempt=3  history=4      Temporal's second attempt
#:
#: Fifteen seconds therefore clears the first refusal with room for a queue that
#: is merely busy, and stays short enough that the watch costs a healthy
#: measurement nothing a person could notice.
ACCEPTANCE_CEILING_SECONDS: Final[float] = 15.0

#: How often the acceptance watch asks. One small RPC, alongside the result the
#: dispatch is already awaiting — the refusal above was visible half a second in.
ACCEPTANCE_POLL_SECONDS: Final[float] = 0.5


class MeasurementOutcome(Enum):
    """What one attempt ESTABLISHED — which is not the same as what it produced.

    The split exists because a caller has to decide what to tell a person, and
    "the work failed" and "nobody said the work failed" send that person to two
    different places. This project's rule on delivery verdicts puts it as: every
    answer except an explicit negative FROM THE DOER is unknown.

    Measured 2026-09-09, which is why it is a type rather than a comment: a
    branch review reported FAILED with the reason "reading the change outlived
    its 1383s ceiling ... the measurement was not cancelled and may still be
    working", and the Temporal execution that dispatch names completed
    successfully minutes later, once the worker carrying it was redeployed. The
    text was honest and the state contradicted it.

        MEASURED       there is an answer, and `reason` is empty
        REFUSED        somebody DOING the work said no, and said why. Only a
                       doer's own negative reaches here: the workflow refusing
                       to read a tree, an unusable address, a dispatch that
                       never left this process because Temporal was unreachable
                       (nothing is running, so nothing can still succeed)
        UNDETERMINED   this attempt gave up and nobody claimed a failure. The
                       work may be finishing right now where we stopped looking
    """

    MEASURED = "measured"
    REFUSED = "refused"
    UNDETERMINED = "undetermined"


@dataclass(frozen=True)
class Reading(Generic[_Measurement]):
    """A measurement, and what the attempt that produced it established.

    Two objects rather than one field on the measurement, and that is the point:
    `ReviewChangeMeasurement.reason` is the DOER's word — the workflow's own
    refusal, decoded off the wire — while an outcome is what the CLIENT worked
    out about a dispatch. Writing the client's finding into the doer's dataclass
    is how "our ceiling expired" comes to read as "the workflow said no", which
    is the exact defect this type exists to end.
    """

    measurement: _Measurement
    outcome: MeasurementOutcome
    #: Why the material above stops short, when a read in pages (ADR-169) failed PART WAY and
    #: kept the pages before the failure. The client's composition, so the client's word — on
    #: the reading, never as the measurement's `reason`: a measurement carrying material AND a
    #: reason reads as a refusal of the whole read (`_outcome_of`), and a reader branching on
    #: that would throw the pages already read away. Empty for a whole read, and for a refusal,
    #: whose reason is the measurement's own.
    unread_reason: str = ""


def _stopped(
    carried: list[DiffHunk], too_large: dict[str, int], reason: str, outcome: MeasurementOutcome,
) -> Reading[ReviewHunksMeasurement]:
    """A hunks read that stopped before the end: a REFUSAL when nothing was read yet, and a read
    PART WAY otherwise — the pages before the stop kept as material, the stop named beside them.
    Material OR a reason on the measurement, never both."""
    if not carried:
        return Reading(ReviewHunksMeasurement(reason=reason, too_large=too_large), outcome)
    return Reading(
        ReviewHunksMeasurement(hunks=carried, too_large=too_large), outcome, unread_reason=reason,
    )


@dataclass(frozen=True)
class _Refusal:
    """Why no answer arrived, and whether anyone PROVED the work would not come."""

    reason: str
    outcome: MeasurementOutcome


def _outcome_of(reason: str) -> MeasurementOutcome:
    """What a measurement the WORKFLOW answered established.

    Derived from the producer's own field rather than restated: `reason` is
    documented in `ReviewChangeMeasurement` as empty exactly when the measurement
    happened, so a non-empty one is the doer saying no — REFUSED, with no second
    opinion about it here.

    ## The invariant this depends on, and where it is held

    Reading `reason` alone is sound only while a producer cannot answer with
    MATERIAL and a reason together: such a measurement would be classified
    REFUSED and its files thrown away. The contract's docstring defines the two
    other combinations and is silent about this one — raised by the peer session
    `ai-council-f1`, which noticed that a classifier in THIS service leans on an
    invariant maintained by discipline in ANOTHER.

    Measured: all nine construction sites in the orchestrator set material or a
    reason, never both. Held by
    `tests/unit/test_contracts/test_a_measurement_carries_material_or_a_reason_never_both.py`,
    which walks those sites through the AST rather than trusting this comment.
    """
    return MeasurementOutcome.REFUSED if reason else MeasurementOutcome.MEASURED


class TemporalChangeMeasurer:
    """Reads a branch's material through the orchestrator, or says why not.

    The client connects LAZILY and is kept, following the group judge beside it:
    a service that connects in its constructor cannot start when Temporal is
    down, and this one must be able to serve reads (`GetReviewState`)
    regardless of whether anything can be measured right now.
    """

    def __init__(
        self, *, host: str, namespace: str, task_queue: str,
        change_id_prefix: str = "review-change-",
        hunks_id_prefix: str = "review-hunks-",
    ) -> None:
        self._host = host
        self._namespace = namespace
        self._task_queue = task_queue
        self._change_prefix = change_id_prefix
        self._hunks_prefix = hunks_id_prefix
        self._client: Client | None = None
        self._lock = asyncio.Lock()

    async def _get_client(self) -> Client:
        if self._client is not None:
            return self._client
        async with self._lock:
            if self._client is None:
                self._client = await Client.connect(
                    self._host, namespace=self._namespace,
                    interceptors=[TracingInterceptor()],
                )
        return self._client

    async def files(
        self, address: ReviewMaterialAddress, *, from_fork: bool = False,
    ) -> Reading[ReviewChangeMeasurement]:
        """Which files changed between the address's two ends.

        Never raises. `address` is positional and has no default: the empty
        address is the addressless posture, and a measurement taken against it
        can only refuse — a default here would hide the caller's omission behind
        a refusal that reads like a broken repository.

        ``from_fork`` asks for the branch's OWN change: from where it left the base line
        whose tip is ``address.base_sha`` (ADR-169). It is part of the dispatch id, so the
        question asked with it never re-attaches to one asked without it.
        """
        digest = self._address_digest(address)
        run_id = f"{self._change_prefix}{digest}{'-fork' if from_fork else ''}"
        answer = await self._ask(
            CHANGE_WORKFLOW_NAME,
            ReviewChangeInput(address=address, measure_from_fork=from_fork),
            run_id=run_id,
            result_type=ReviewChangeMeasurement,
        )
        if isinstance(answer, _Refusal):
            return Reading(
                ReviewChangeMeasurement(reason=answer.reason), answer.outcome,
            )
        return Reading(answer, _outcome_of(answer.reason))

    async def hunks(
        self, address: ReviewMaterialAddress, files: Sequence[ChangedFile],
    ) -> Reading[ReviewHunksMeasurement]:
        """The hunks for exactly these files, both ends of a rename included.

        Never raises. `files` carries whole `ChangedFile` records rather than
        paths because `-M` needs both ends of a rename in the pathspec to match
        it — asked for the new path alone, git prints a whole-file addition and
        every untouched line becomes reviewable material.

        **Read in pages (ADR-169).** The files go out in requests no heavier than
        `HUNKS_REQUEST_CAP_BYTES`, and each request is asked again from where its
        answer stopped (`ReviewHunksMeasurement.unread_from`) until it stops stopping —
        the DOER bounds every answer by `REVIEW_HUNKS_ANSWER_CAP_BYTES`, so no page can
        reach Temporal's result wall however large the change. A file too heavy for any
        answer comes back named in ``too_large``. A page that fails keeps what the pages
        before it carried: the findings on those files can still be placed.
        """
        if not files:
            # Answered here rather than by starting a workflow to learn it. The
            # sibling check inside `ReviewHunksWorkflow` guards a different
            # cost — the clone its prologue would stand up — and covers callers
            # this class does not front; this one saves the dispatch.
            return Reading(ReviewHunksMeasurement(), MeasurementOutcome.MEASURED)

        carried: list[DiffHunk] = []
        too_large: dict[str, int] = {}
        for request in _requests(files, cap=HUNKS_REQUEST_CAP_BYTES):
            remaining = request
            while remaining:
                run_id = f"{self._hunks_prefix}{self._files_digest(address, remaining)}"
                answer = await self._ask(
                    HUNKS_WORKFLOW_NAME,
                    ReviewHunksInput(address=address, files=list(remaining)),
                    run_id=run_id,
                    result_type=ReviewHunksMeasurement,
                )
                if isinstance(answer, _Refusal):
                    return _stopped(carried, too_large, answer.reason, answer.outcome)
                carried.extend(answer.hunks)
                too_large.update(answer.too_large)
                if answer.reason:
                    return _stopped(carried, too_large, answer.reason, _outcome_of(answer.reason))
                if not answer.unread_from:
                    break
                if not 0 < answer.unread_from < len(remaining):
                    # A page that stopped at its first file, or past its last, made no
                    # progress: asking again would ask the same question forever.
                    return _stopped(carried, too_large, (
                        f"the material of this change could not be read to the end: "
                        f"the reader stopped at file {answer.unread_from} of the "
                        f"{len(remaining)} it was asked about (dispatch {run_id}), "
                        f"which is no progress. Root cause: an orchestrator whose "
                        f"hunks read pages differently from this review-service. "
                        f"Next step: deploy both from one release"
                    ), MeasurementOutcome.REFUSED)
                remaining = remaining[answer.unread_from:]
        return Reading(
            ReviewHunksMeasurement(hunks=carried, too_large=too_large),
            MeasurementOutcome.MEASURED,
        )

    async def _ask(
        self, name: str, arg: object, *,
        run_id: str, result_type: type[_Measurement],
    ) -> _Measurement | _Refusal:
        """Run one measurement workflow, or say why no answer arrived.

        A `_Refusal` return IS the failure channel: both measurements carry a
        `reason` field of their own, and composing the failure into the right
        dataclass is the caller's one line. Keeping the wording here means the
        two roads cannot drift into two accounts of one outage.

        ## The dispatch is split from the wait, and the split is the classifier

        Before the dispatch, a failure means NOTHING IS RUNNING — Temporal was
        unreachable, the address could not be sent — so no later event can turn
        it into an answer, and it is REFUSED. After the dispatch, an execution
        exists: only the workflow reaching a terminal failure is the doer's
        negative; everything else we learn is about US giving up, and reporting
        that as a failure is the defect measured on 2026-09-09, where a run
        declared FAILED completed successfully minutes later.
        """
        budget = review_measure_budget_seconds()
        try:
            client = await self._get_client()
            handle = await client.start_workflow(
                name, arg,
                id=run_id,
                task_queue=self._task_queue,
                result_type=result_type,
            )
        except WorkflowAlreadyStartedError:
            # NOT the generic branch below, and naming it apart is the point:
            # this measurement is healthy and in flight. The id is derived from
            # what is asked, so an identical dispatch arriving while the first
            # is still working — a double click, a retried call, two terminals —
            # lands on the same id and Temporal refuses it. Calling that "could
            # not reach the orchestrator" sends the reader to check Temporal and
            # the queue for a system that is at that moment doing exactly what
            # they asked.
            logger.info(
                "review measurement %s is already in flight; the duplicate was "
                "refused rather than measured twice", run_id,
            )
            return _Refusal(
                "this exact measurement is already running and has not finished "
                f"yet (dispatch {run_id}). Nothing was read twice; wait for the "
                "measurement in flight rather than starting another.",
                # Nothing failed at all — the work is in flight somewhere else.
                MeasurementOutcome.UNDETERMINED,
            )
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            wall = start_refused_at(exc)
            if wall is not None:
                logger.warning(
                    "review measurement %s was refused by Temporal at its %s wall; nothing "
                    "was started", run_id, wall.size,
                )
                return _Refusal(
                    f"the change could not be read: the request to read it was never "
                    f"started — Temporal refused it at its {wall.size} wall (dispatch "
                    f"{run_id}). Nothing was measured, so no line could be reviewed. Root "
                    f"cause: the request is over {wall.knob} (the Temporal 1.29.7 default; "
                    f"nothing in this deployment sets it). Next step: review a narrower "
                    f"change, or check the Temporal server's dynamic config for {wall.knob}.",
                    # Never started, so no later event can turn it into an answer.
                    MeasurementOutcome.REFUSED,
                )
            logger.warning(
                "review measurement %s could not be dispatched via %s", run_id, name,
                exc_info=True,
            )
            return _Refusal(
                f"the change could not be read: {exc}. Nothing about this "
                f"branch was measured, so no line could be reviewed.",
                # REFUSED, and this is the one client-side failure that earns it:
                # the dispatch never left this process, so no execution exists
                # and no later event can turn this into an answer.
                MeasurementOutcome.REFUSED,
            )

        try:
            return await self._answer_or_refusal(
                handle, run_id=run_id, budget=budget,
            )
        except TimeoutError:
            # NOT the generic branch below: `str(TimeoutError())` is the EMPTY
            # STRING, so the generic sentence would render "could not measure
            # the change: ." — a dangling colon where the cause belongs, for the
            # one exception this call is most likely to raise.
            #
            # `wait_for` abandons the RESULT poll rather than cancelling the
            # workflow, so the measurement really may still be running. It keeps
            # nothing either way: the answer is read HERE, after this wait.
            logger.warning(
                "review measurement %s outlived its %.0fs ceiling; the workflow "
                "was NOT cancelled and may still be running, but nothing it "
                "produces will be read", run_id, budget,
            )
            return _Refusal(
                f"reading the change outlived its {budget:.0f}s ceiling "
                f"(dispatch {run_id}). The measurement was not cancelled and may "
                f"still be working, but its answer is read here, after this "
                f"wait, so this attempt leaves nothing to reuse. Next step: ask "
                f"again — while the abandoned run is still open the repeat is "
                f"refused as a duplicate, and once it has closed the new one "
                f"reads the tree afresh. If it keeps outliving the ceiling, the "
                f"change is larger than the budget allows: review a narrower "
                f"branch, or raise REVIEW_PROLOGUE_BUDGET_SECONDS.",
                # The sentence above already says the workflow may still be
                # working. Marking this REFUSED would put the opposite claim in
                # the state beside the same words — measured 2026-09-09, when a
                # run reported FAILED on this exact text and the execution it
                # named went on to COMPLETE.
                MeasurementOutcome.UNDETERMINED,
            )
        except WorkflowFailureError as exc:
            # The doer's own negative, and the only one on this side of the
            # dispatch: the execution reached a terminal FAILED state. Everything
            # else after a successful dispatch is us losing sight of it.
            if result_refused(exc):
                # The server terminated it for the size of its ANSWER: the change was
                # read, and asking again the same way meets the same wall.
                logger.warning(
                    "review measurement %s read the change and could not return it: the "
                    "result is over Temporal's payload ceiling", run_id,
                )
                return _Refusal(
                    f"the change was read and its answer could not be returned: Temporal "
                    f"refused the measurement's result as larger than its payload ceiling "
                    f"and terminated it (dispatch {run_id}). Nothing about this branch was "
                    f"measured, so no line could be reviewed. Root cause: the answer is over "
                    f"`limit.blobSize.error` (2 MiB by default on Temporal 1.29.7). Next step: "
                    f"review a narrower change.",
                    MeasurementOutcome.REFUSED,
                )
            logger.warning(
                "review measurement %s failed inside the workflow", run_id,
                exc_info=True,
            )
            return _Refusal(
                f"the change could not be read: the measurement workflow failed "
                f"({exc}). Nothing about this branch was measured, so no line "
                f"could be reviewed.",
                MeasurementOutcome.REFUSED,
            )
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            logger.warning(
                "review measurement %s failed via %s", run_id, name,
                exc_info=True,
            )
            return _Refusal(
                f"the answer to this measurement could not be read: {exc} "
                f"(dispatch {run_id}). The workflow was dispatched and was not "
                f"cancelled, so it may be working or already finished; what "
                f"broke is the read. Next step: ask again — the id is derived "
                f"from the question, so a repeat re-attaches to the run in "
                f"flight rather than starting a second one.",
                # UNDETERMINED: an execution exists and nobody said it failed.
                MeasurementOutcome.UNDETERMINED,
            )

    async def _answer_or_refusal(
        self, handle: WorkflowHandle[Any, _Measurement], *,
        run_id: str, budget: float,
    ) -> _Measurement | _Refusal:
        """The measurement's answer, or the worker's refusal — whichever lands first.

        Two reads of one dispatch, racing, because they answer two questions with
        two horizons: `result()` says whether the measurement FINISHED, and the
        watch says whether anyone AGREED TO DO IT. Awaiting only the first is
        what made a refusal look like twenty-three minutes of work.

        Raises `TimeoutError` on the outer budget so the caller's existing branch
        keeps owning that wording — the ceiling has one account of itself.

        ## What this does NOT do

        It watches the FIRST workflow task and nothing after it. A workflow that
        was accepted and then wedged — an activity retrying forever, a signal
        nobody answers — is invisible here by construction, and stays the long
        ceiling's business. That gap is real and this is not a detector of it.
        """
        started = time.monotonic()
        answer = asyncio.ensure_future(handle.result())
        watch = asyncio.ensure_future(self._refusal(handle, run_id=run_id))
        try:
            done, _ = await asyncio.wait(
                {answer, watch},
                timeout=budget,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise TimeoutError
            if answer in done:
                return answer.result()
            refusal = watch.result()
            if refusal:
                # UNDETERMINED, never REFUSED, and that took a measurement to
                # settle: `WorkflowTaskFailedCause` puts "this worker does not
                # carry the class" and "the workflow body raised" in ONE bucket
                # (14, WORKFLOW_WORKER_UNHANDLED_FAILURE), so a workflow-task
                # failure cannot be read as a verdict on the work. Proof that it
                # is not: the live case that started all this — a worker refused
                # `ReviewChangeWorkflow` by name, and the same execution
                # COMPLETED after the worker was redeployed. Temporal keeps
                # retrying, so the work may still succeed. Raised by the peer
                # session `ai-council-f1` against an earlier version of this
                # code that minted a proven negative here.
                return _Refusal(refusal, MeasurementOutcome.UNDETERMINED)
            # The watch stopped without proving anything — a slow queue, a
            # blinded read, a bumped attempt nobody explained. It has no verdict
            # to offer, so the long ceiling gets what is left of its budget.
            return await asyncio.wait_for(
                answer, timeout=max(0.0, budget - (time.monotonic() - started)),
            )
        finally:
            for task in (answer, watch):
                task.cancel()

    async def _refusal(
        self, handle: WorkflowHandle[Any, Any], *, run_id: str,
    ) -> str:
        """Why a worker refused this workflow, or `""` if none is PROVEN to have.

        Only the worker's own reply mints a verdict here. Temporal bumps the
        pending task's attempt on a failure AND on a workflow-task timeout, and
        the two are different events: the first is a worker saying no, the second
        is a worker saying nothing. An attempt with no `WorkflowTaskFailed` event
        behind it therefore returns `""` — "we could not tell" is the honest
        answer, and naming it as a refusal would put a cause in the record that
        nobody stated.

        ## What this does NOT do

        It cannot tell "no worker polls this queue at all" from "a worker is
        merely slow": both leave the attempt at 1, and neither is anybody's
        reply. Only a refusal is provable from here.
        """
        deadline = time.monotonic() + ACCEPTANCE_CEILING_SECONDS
        while time.monotonic() < deadline:
            try:
                description = await handle.describe()
            except Exception:  # noqa: BLE001 - a second read, never a verdict
                logger.warning(
                    "could not read whether a worker took review measurement %s; "
                    "the measurement itself is unaffected", run_id, exc_info=True,
                )
            else:
                if description.raw_description.pending_workflow_task.attempt > 1:
                    return await self._worker_reply(handle, run_id=run_id)
            await asyncio.sleep(ACCEPTANCE_POLL_SECONDS)
        return ""

    @staticmethod
    async def _worker_reply(
        handle: WorkflowHandle[Any, Any], *, run_id: str,
    ) -> str:
        """The last thing a worker said about this workflow's first task."""
        message = ""
        try:
            async for event in handle.fetch_history_events():
                if event.WhichOneof("attributes") == (
                    "workflow_task_failed_event_attributes"
                ):
                    message = (
                        event.workflow_task_failed_event_attributes.failure.message
                    )
        except Exception:  # noqa: BLE001 - a second read, never a verdict
            logger.warning(
                "review measurement %s was retried by Temporal and its history "
                "could not be read; no cause is claimed", run_id, exc_info=True,
            )
            return ""

        if not message:
            # An attempt was spent and no worker left a reply: the task was
            # STARTED and never answered. Silence is not a refusal, so nothing is
            # returned and the long ceiling keeps the case.
            logger.warning(
                "review measurement %s had a workflow task retried with no "
                "failure recorded — a worker took it and did not answer; no "
                "cause is claimed", run_id,
            )
            return ""

        logger.warning(
            "a worker refused review measurement %s: %s", run_id, message,
        )
        return (
            f"a worker refused this measurement (dispatch {run_id}): {message}. "
            f"The workflow was not cancelled — Temporal keeps retrying the task, "
            f"so it will run as soon as the cause is fixed; what this attempt "
            f"lost is its own read of the answer. Next step: the sentence above "
            f"comes from the worker itself, not from this service. Fix what it "
            f"names on the orchestrator — a workflow the running image does not "
            f"carry means the image is older than the code — then ask again."
        )

    @staticmethod
    def _address_digest(address: ReviewMaterialAddress) -> str:
        """A stable id for asking about ONE pair of ends.

        Content, not a clock: a genuine retry reuses the id, and two different
        addresses are two different questions. What it is NOT is run-level
        deduplication — the default `WorkflowIDReusePolicy` refuses a duplicate
        only while the previous run is RUNNING (measured 2026-09-02: three
        COMPLETED executions under one derived id), so this keeps two dispatches
        apart and nothing more.
        """
        joined = "\x1d".join([
            address.project_id, address.repo_id,
            address.base_sha, address.head_sha,
        ])
        return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:24]

    @classmethod
    def _files_digest(
        cls, address: ReviewMaterialAddress, files: Sequence[ChangedFile],
    ) -> str:
        """The same, for a subset of the change.

        Both ends of every file go in — two asks that differ only by a rename's
        old path are two different pathspecs and two different answers.

        SORTED before joining: a dict or a set upstream can reorder without
        changing what is asked, and an order-sensitive id would turn that into a
        second full measurement — a clone stood up and a tree read again for an
        answer already in hand. The count survives so a subset cannot collide
        with its superset.
        """
        material = sorted(f"{f.path}\x1f{f.previous_path}" for f in files)
        joined = (
            cls._address_digest(address)
            + f"#{len(files)}"
            + "\x1e".join(["", *material])
        )
        return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:24]



def _requests(
    files: Sequence[ChangedFile], *, cap: int,
) -> list[list[ChangedFile]]:
    """*files* cut into requests whose file list weighs at most *cap* on the wire, in order.

    A list costs its brackets and a comma between items beyond the items themselves, and both
    are counted: 2 400 files a request are 2 400 bytes a request past a sum of the items alone.
    """
    requests: list[list[ChangedFile]] = []
    current: list[ChangedFile] = []
    used = 2
    for file in files:
        weight = wire_bytes(file) + 1
        if current and used + weight > cap:
            requests.append(current)
            current, used = [], 2
        current.append(file)
        used += weight
    if current:
        requests.append(current)
    return requests


class HunkMeasurer(Protocol):
    """The one thing `MeasuredHunkReader` needs: the material of named files.

    Narrow to `hunks` on purpose, and the mirror of `ReviewChangeMeasurer` in the
    servicer, which is narrow to `files`. `TemporalChangeMeasurer` satisfies both;
    neither holder can reach the other's question, so the two asks of the branch
    road cannot quietly become one component's business.
    """

    async def hunks(
        self, address: ReviewMaterialAddress, files: Sequence[ChangedFile],
    ) -> Reading[ReviewHunksMeasurement]: ...


class MeasuredHunkReader:
    """The measurer, in the shape a RUN asks its late question in.

    `run_review` asks a `HunkReader` for "these files, their hunks"; the measurer
    answers "these files, at this address". The address is bound per RUN by
    `ReviewRunner`, so one instance of this is shared by every run of every
    project and holds no line of its own.

    ## What it does NOT do

    It never raises, and that is the contract rather than politeness: this call
    happens after every group has answered, so an exception here would discard
    the whole run's judgements to report a failed read. The measurer already
    answers with data; this only has to avoid reintroducing an exception of its
    own.

    It reads no repository and decides nothing about what is readable. A file
    whose hunks come back empty stays empty — a binary change and a failed read
    are told apart by the reason, at both ends, and never by the count.
    """

    def __init__(self, measurer: HunkMeasurer) -> None:
        self._measurer = measurer

    async def __call__(
        self,
        files: Sequence[DiffFile],
        *,
        address: ReviewMaterialAddress,
    ) -> HunkReading:
        try:
            answer = await self._measurer.hunks(address, [
                # BOTH ends, because `-M` matches a rename only when the old path
                # is in the pathspec too: asked for the new one alone git prints a
                # whole-file addition, the reviewer is handed untouched lines as
                # new work, and every finding it raises then ANCHORS.
                #
                # The identity fields are deliberately not rebuilt. `diff_hunks`
                # reads a file's two ends and nothing else, and a blob sha copied
                # here would be a second statement of the unit's identity, kept in
                # step by nobody.
                ChangedFile(
                    operation=file.operation,
                    path=file.path,
                    previous_path=file.previous_path,
                )
                for file in files
            ])
        except Exception as exc:  # noqa: BLE001 - the cause becomes the answer
            logger.warning(
                "the late hunk read for %s/%s failed",
                address.project_id, address.repo_id, exc_info=True,
            )
            return HunkReading(
                unreadable_reason=f"the material of this change could not be read: {exc}",
            )

        # The OUTCOME is deliberately not branched on here. This read happens
        # after every group has answered, so its failure degrades the run rather
        # than ending it — `unreadable_reason` is what the report carries either
        # way, and "the doer refused" and "we stopped looking" both leave the
        # same hole in the material. The distinction is load-bearing for a run's
        # VERDICT, and this read does not produce one.
        return HunkReading(
            hunks=tuple(
                Hunk(
                    file_path=hunk.file_path,
                    new_start=hunk.new_start,
                    lines=tuple(hunk.lines),
                )
                for hunk in answer.measurement.hunks
            ),
            unreadable_reason="; ".join(filter(None, (
                answer.measurement.reason,
                # A read that stopped PART WAY (ADR-169): the hunks above are what it read.
                answer.unread_reason,
                _too_large_to_carry(answer.measurement.too_large),
            ))),
        )


def _too_large_to_carry(too_large: dict[str, int]) -> str:
    """Why the findings on these files have no line: each file's material alone is heavier
    than one answer may carry back, so it was never read. Every file named, with its weight —
    a reader acting on this needs to know which findings it covers."""
    if not too_large:
        return ""
    listed = ", ".join(f"{path} ({weight} bytes)" for path, weight in sorted(too_large.items()))
    return (
        f"the material of {len(too_large)} file(s) is too large for one answer to carry back "
        f"(over {REVIEW_HUNKS_ANSWER_CAP_BYTES} bytes as Temporal would carry it), so findings "
        f"on them could not be placed on a line: {listed}. Next step: read those findings "
        f"against the file itself"
    )

__all__ = [
    "CHANGE_WORKFLOW_NAME",
    "HUNKS_WORKFLOW_NAME",
    "HunkMeasurer",
    "MeasuredHunkReader",
    "MeasurementOutcome",
    "Reading",
    "TemporalChangeMeasurer",
]
