"""Handing the composed groups to the model, through Temporal.

`domain.run.run_review` takes a ``judge`` callable and holds no opinion about
how the groups are judged. This is the one implementation of it, and everything
transport-shaped lives here so the domain can be exercised at full fidelity with
no Temporal server anywhere near it.

## Why review-service starts the workflow itself

The orchestrator OWNS the workflow; it does not own every caller of one. The
precedent is `graph_service.apoc_export.TemporalApocExportTrigger` — a service
that is not a Temporal worker but is a Temporal client — and the placement rule
that came out of it is what puts the contract types in
`ai_council_shared.workflows.review_groups` rather than in either service.

The workflow is started BY NAME. review-service does not import the orchestrator
package and the orchestrator does not import this one; what crosses is the shared
dataclass and a string. That is the same discipline the orchestrator uses toward
the host worker, pointed the other way.

## This one WAITS, and that is the difference from the APOC precedent

`TemporalApocExportTrigger` is fire-and-forget: it starts a debouncer and drops
every failure, because a missed backup trigger is recoverable and a raised one
would break the mutation that caused it. Here the RESULT is the whole point — a
run with no judgements has nothing to record — so this awaits the workflow and
turns every failure into a REASON on every group rather than an exception.

That shape is not a courtesy to the caller. `run_review` maps outcomes onto
groups positionally and records a reason against each unit of a failed group; an
exception instead would take the run and every OTHER group's answer with it, and
the ledger would sweep those units into `failed` with no cause of their own.

## The budget is derived, not restated

Each dispatch is waited out under `review_run_budget_seconds` of its own calls,
and the waits add up to the run's ceiling. Restating a number here would be a
second cap that drifts from the one `agent_budgets` declares — and the innermost
clock (the activity's own `run_agent` timeout) is derived from the same constant,
so all of them move together or none of them do.

## One wave per dispatch, and every dispatch bounded by its sender (ADR-169)

Until 2026-09-25 a whole run was ONE workflow start. In production, 199 calls went
out in one 12 939 026-byte message, Temporal's frontend refused it at 4 MiB, and the
run said "could not reach the model" (``knowledge/note/051d7b47…``). Now a run is
cut into dispatches of `REVIEW_CALLS_IN_FLIGHT` calls — the wave the workflow runs
anyway — sent one after another. The groups name their rules instead of carrying
them (contract v10), each call's own weight is capped by the domain
(`REVIEW_CALL_CAP_BYTES`), each answer by the host worker (`REVIEW_REPLY_CAP_BYTES`),
and this module weighs the whole dispatch before sending it
(`REVIEW_DISPATCH_CAP_BYTES`) — so both directions of every message are bounded by
construction, and the check here turns a broken construction into a named refusal
instead of a server's.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from ai_council_shared.agent_budgets import (
    REVIEW_CALLS_IN_FLIGHT,
    review_run_budget_seconds,
)
from ai_council_shared.agent_job_contract import (
    REVIEW_CALL_CAP_BYTES,
    ReviewAnswerEnvelopeError,
    ReviewGroupInput,
    unwrap_review_answer,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.converter import DataConverter
from temporalio.exceptions import WorkflowAlreadyStartedError

from review_service.domain.run import GroupJudgement
from review_service.run_progress import current_progress
from review_service.temporal_walls import result_refused, start_refused_at

logger = logging.getLogger(__name__)

#: Started by NAME — no compile-time coupling in either direction.
WORKFLOW_NAME = "ReviewGroupsWorkflow"

#: The heaviest dispatch this judge sends, weighed as Temporal encodes it. A wave of calls at
#: the domain's per-call cap (`REVIEW_CALL_CAP_BYTES`): 16 x 96 KiB = 1.5 MiB, under the
#: 2 MiB ``limit.blobSize.error`` with room for the input's own frame. Construction keeps a
#: dispatch below it; weighing it anyway turns a construction that broke into a sentence of
#: ours rather than a refusal of the server's.
REVIEW_DISPATCH_CAP_BYTES = REVIEW_CALLS_IN_FLIGHT * REVIEW_CALL_CAP_BYTES

class TemporalGroupJudge:
    """A ``run_review`` judge backed by ``ReviewGroupsWorkflow``.

    The client connects LAZILY and is kept, following the APOC trigger: a service
    that connects in its constructor cannot start when Temporal is down, and this
    one must be able to serve reads (`GetReviewState`) regardless.
    """

    def __init__(
        self, *, host: str, namespace: str, task_queue: str,
        run_id_prefix: str = "review-groups-",
    ) -> None:
        self._host = host
        self._namespace = namespace
        self._task_queue = task_queue
        self._prefix = run_id_prefix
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

    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str,
    ) -> Sequence[GroupJudgement]:
        """Judge every group, or report why each one could not be judged.

        Never raises. A transport failure is not a different kind of event from a
        model refusal as far as coverage is concerned — both mean "these units
        were not checked, and here is the cause" — and raising would additionally
        discard the answers of every group that DID come back.

        ``address`` is keyword-only and has NO DEFAULT, deliberately. A default
        could only be the empty address, which is the blind posture — and the
        blind posture is indistinguishable from the sighted one until a review
        comes back judged against a knowledge base nobody could read. Every
        caller answers the question instead of inheriting an answer.

        ``rules_project_id`` names the project whose rules the groups name
        (`ReviewGroupInput.rule_refs`): the workflow stages that project's rule
        bodies before any group goes out. No default either, for the same reason —
        the blind road has no address, and still has rules.

        The run goes out one wave at a time — see the module docstring — and a
        dispatch that fails costs its own groups only.
        """
        if not groups:
            return []
        # The RUN's name for the tree all its dispatches stand in: derived from the
        # whole question, so a retried run finds its tree and a different run cannot.
        checkout_name = self._workflow_suffix(groups, address)
        progress = current_progress()
        if progress is not None:
            progress.planned(len(groups))
        judgements: list[GroupJudgement] = []
        for start in range(0, len(groups), REVIEW_CALLS_IN_FLIGHT):
            wave = groups[start:start + REVIEW_CALLS_IN_FLIGHT]
            judgements.extend(await self._dispatch(
                wave, address=address, rules_project_id=rules_project_id,
                checkout_name=checkout_name,
            ))
            if progress is not None:
                progress.answered(len(wave))
        return judgements

    async def _dispatch(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str,
        checkout_name: str,
    ) -> list[GroupJudgement]:
        """ONE wave, as one `ReviewGroupsWorkflow` execution; never raises."""
        # The id is derived from what THIS dispatch asks — its own groups at its own
        # address — so a retried run's dispatches collide with themselves while in
        # flight and no two dispatches of one run share one.
        run_id = f"{self._prefix}{self._workflow_suffix(groups, address)}"
        dispatch = ReviewGroupsInput(
            groups=list(groups), address=address,
            rules_project_id=rules_project_id, checkout_name=checkout_name,
        )
        weight = await self._weigh(dispatch)
        if weight > REVIEW_DISPATCH_CAP_BYTES:
            # Unreachable while the construction holds (every call is capped by the
            # domain); here so that a construction that broke is OUR named refusal,
            # before anything is sent, and not the server's.
            logger.warning(
                "review dispatch %s weighs %d bytes, over the %d-byte cap; not sent",
                run_id, weight, REVIEW_DISPATCH_CAP_BYTES,
            )
            reason = (
                f"this part of the review was not sent: it weighs {weight} bytes as "
                f"Temporal would carry it, over the {REVIEW_DISPATCH_CAP_BYTES}-byte cap "
                f"one dispatch may weigh. Nothing was judged and no model was called. "
                f"Root cause: a review call is capped at {REVIEW_CALL_CAP_BYTES} bytes "
                f"and a dispatch carries at most {REVIEW_CALLS_IN_FLIGHT} calls, so this "
                f"is a construction that no longer holds — a defect of review-service, "
                f"not of this change. Next step: report it with the dispatch id "
                f"{run_id}."
            )
            return [GroupJudgement(reason=reason) for _ in groups]
        budget = review_run_budget_seconds(len(groups))
        try:
            client = await self._get_client()
            outcomes = await asyncio.wait_for(
                client.execute_workflow(
                    WORKFLOW_NAME,
                    dispatch,
                    id=run_id,
                    task_queue=self._task_queue,
                    result_type=list[ReviewGroupOutcome],
                ),
                timeout=budget,
            )
        except WorkflowAlreadyStartedError:
            # NOT the generic failure below, and the difference is the whole
            # point of naming it: this run is healthy and in flight. The id is
            # derived from what is asked, so an identical dispatch arriving
            # while the first is still working — a double click, a retried HTTP
            # call, two terminals — lands on the same id and Temporal refuses
            # it. Reporting that as "could not reach the model" sends the reader
            # to check Temporal, the queue and the vendor CLI for a system that
            # is at that moment doing exactly what they asked.
            logger.info(
                "review dispatch %s is already in flight; the duplicate was "
                "refused rather than run twice", run_id,
            )
            reason = (
                "this exact review is already running and has not finished yet "
                f"(dispatch {run_id}). Nothing was judged twice; wait for the "
                "run in flight rather than starting another."
            )
            return [GroupJudgement(reason=reason) for _ in groups]
        except TimeoutError:
            # NOT the generic branch below, for two independent reasons.
            #
            # `str(TimeoutError())` is the EMPTY STRING, so the generic sentence
            # rendered as "could not reach the model: . No group ... was judged"
            # — a dangling colon where the cause belongs, for the one exception
            # this call is most likely to raise.
            #
            # And "no group was judged" is the wrong half to correct. `wait_for`
            # abandons the RESULT poll rather than cancelling the workflow, so
            # the run really is still going and groups really are still being
            # judged — but every judgement comes back THROUGH this call, and
            # `run_review` composes and stores only after it returns. So the
            # abandoned run keeps NOTHING: the model time is spent, and the next
            # run re-selects every unit, because a unit with no stored result is
            # exactly what `plan_run` picks up again.
            #
            # An earlier wording promised the reader that re-running "will report
            # it as already in flight rather than judging anything twice". That
            # is a RUNTIME DEFAULT and it holds only while the abandoned
            # execution is open: nothing here passes `id_reuse_policy`, and
            # temporalio's default is ALLOW_DUPLICATE, which refuses a duplicate
            # only against a RUNNING execution. Measured 2026-09-02 against the
            # live server — three COMPLETED executions under one derived id. The
            # branch that may say "already in flight" is the one Temporal
            # actually refused, above; this one may not borrow its sentence.
            logger.warning(
                "review dispatch %s outlived its %.0fs ceiling for %d group(s); "
                "the workflow was NOT cancelled and may still be running, but "
                "nothing it produces will be recorded",
                run_id, budget, len(groups),
            )
            reason = (
                f"this part of the review outlived its {budget:.0f}s ceiling before "
                f"answering (dispatch {run_id}). The run was not cancelled and "
                f"may still be working, but nothing it produces is kept — the "
                f"answers are recorded here, after this wait, so this part leaves "
                f"no result to reuse. Next step: run the review again; while the "
                f"abandoned dispatch is still open the repeat is refused as a "
                f"duplicate, and once it has closed the new run judges these "
                f"groups afresh. If it keeps outliving the ceiling, a call is "
                f"genuinely slower than the budget allows — raise "
                f"REVIEW_GROUP_BUDGET_SECONDS."
            )
            return [GroupJudgement(reason=reason) for _ in groups]
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            return self._refused(exc, groups, run_id, weight)

        if len(outcomes) != len(groups):
            # Refused rather than zipped short — `run_review` maps positionally,
            # so a short answer would attribute one group's findings to another's
            # units. Reported as a per-group reason so the run still finishes and
            # says what happened, instead of raising into a caller that would
            # then have no coverage at all.
            reason = (
                f"the review workflow answered {len(outcomes)} of {len(groups)} "
                f"groups, so no answer could be safely matched to its units"
            )
            return [GroupJudgement(reason=reason) for _ in groups]

        return [
            _judgement(outcome, sent=group)
            for outcome, group in zip(outcomes, groups, strict=True)
        ]

    def _refused(
        self, exc: BaseException, groups: Sequence[ReviewGroupInput], run_id: str,
        weight: int,
    ) -> list[GroupJudgement]:
        """A dispatch the server or the transport refused, classified by its CAUSE.

        Both size walls get their own sentence, because they are two different
        facts about the server and neither is about the model: a reader sent to
        check the vendor CLI, the agent-job worker and the queue would find all
        three healthy. The generic branch rendered them plausibly — "could not reach
        the model: Blob data size exceeds limit.." reads as a sentence — which is how
        the 4 MiB one survived into production (2026-09-25).
        """
        wall = start_refused_at(exc)
        if wall is None:
            return self._not_a_size_refusal(exc, groups, run_id)
        logger.warning(
            "review dispatch %s (%d bytes, %d group(s)) was refused by Temporal "
            "at its %s wall; nothing was started", run_id, weight, len(groups), wall.size,
        )
        reason = (
            f"this part of the review was never started: Temporal refused the "
            f"dispatch ({weight / (1024 * 1024):.1f} MiB) at its {wall.size} wall. "
            f"Nothing was judged and no model was called — the refusal happens in "
            f"the server's frontend, so the queue, the worker and the vendor CLI "
            f"are not implicated. Root cause: this dispatch is over {wall.knob} "
            f"(the Temporal 1.29.7 default; nothing in this deployment sets it), "
            f"which a dispatch capped at {REVIEW_DISPATCH_CAP_BYTES} bytes cannot "
            f"reach unless the server's limit was LOWERED. Next step: check the "
            f"Temporal server's dynamic config for {wall.knob}."
        )
        return [GroupJudgement(reason=reason) for _ in groups]

    @staticmethod
    def _not_a_size_refusal_reason(exc: BaseException) -> str:
        """The generic sentence, in ONE place.

        It stood twice for an afternoon, which is what
        `carry-the-cause-into-the-user-visible-failure-record` rule 6 forbids:
        the wording is a contract with the reader, two copies drift, and the
        drift is silent. Raised by the peer session `ai-council-4f`.
        """
        return (
            f"the review run could not reach the model: {exc}. No group in this "
            f"part of the run was judged."
        )

    def _not_a_size_refusal(
        self, exc: BaseException, groups: Sequence[ReviewGroupInput],
        run_id: str,
    ) -> list[GroupJudgement]:
        """Everything the outgoing size branch did not claim: two shapes."""
        if result_refused(exc):
            # The RETURN leg of the same ceiling, and the mirror image of the
            # branch above in every way that matters to the reader: the model
            # WAS called, every group WAS judged, and the answers were destroyed
            # on the way back. "Could not reach the model" would be false twice
            # over, and "review fewer files" is right here for a different reason
            # than the one the timeout branch gives.
            #
            # The hoist cannot help this leg. It lifts DUPLICATION, and findings
            # have none — they are data, growing with the same change size that
            # grows the group count. Raised by `ai-council-4f`, who named the
            # fork; which side it falls on was measured rather than reasoned
            # about, at `temporal_walls.RESULT_WALL`.
            logger.warning(
                "review dispatch %s judged %d group(s) and could not return "
                "them: the result is over Temporal's payload ceiling and the "
                "execution was terminated, so the model time is spent",
                run_id, len(groups),
            )
            reason = (
                f"this review was judged and its answers could not be returned: "
                f"Temporal refused the workflow's result as larger than its "
                f"payload ceiling and terminated the run (dispatch {run_id}). "
                f"The model was called and its time is spent; nothing was "
                f"recorded, so the next run judges every unit afresh. Root "
                f"cause: every group's findings come back in ONE message, and "
                f"this run's are over the server's `limit.blobSize.error` (2 MiB "
                f"by default on Temporal 1.29.7; nothing in this deployment sets "
                f"it). Every answer is capped by the host worker "
                f"(REVIEW_REPLY_CAP_BYTES) and a dispatch carries one wave of them, "
                f"so this is a construction that no longer holds — a worker older "
                f"than contract v10, or a lowered server limit. Next step: update the "
                f"host worker to this release and run the review again; the id is "
                f"free again, so a repeat is not refused as a duplicate."
            )
            return [GroupJudgement(reason=reason) for _ in groups]

        logger.warning(
            "review group dispatch failed for %d group(s), run=%s",
            len(groups), run_id, exc_info=True,
        )
        reason = self._not_a_size_refusal_reason(exc)
        return [GroupJudgement(reason=reason) for _ in groups]

    @staticmethod
    async def _weigh(dispatch: ReviewGroupsInput) -> int:
        """How many bytes the dispatch weighs as Temporal will carry it.

        Through `DataConverter.default` because that is what actually encodes it: this
        client passes no `data_converter`, so the default IS the wire
        (`test_the_encoding_the_byte_gate_measures_is_the_one_on_the_wire.py`). A second
        implementation of the encoding would report a number about itself.
        """
        payloads = await DataConverter.default.encode([dispatch])
        return sum(len(p.data) for p in payloads)

    @staticmethod
    def _workflow_suffix(
        groups: Sequence[ReviewGroupInput], address: ReviewMaterialAddress,
    ) -> str:
        """A stable id for this dispatch, derived from WHAT IS ASKED.

        Content, not a clock: a genuine retry reuses the id. Content, not only
        the anchors: two different diffs over the same directories are two
        different questions and must not share one id.

        ## What this id does NOT do, measured rather than assumed

        An earlier version derived the material from anchors and a count, and
        said Temporal would "refuse the duplicate instead of running every group
        a second time". Measured 2026-09-02 against the live server after three
        dispatches of one review — three COMPLETED executions under one id. The
        default `WorkflowIDReusePolicy` refuses a duplicate only while the
        previous run is RUNNING; once it closes the same id starts a fresh run.

        So this id is not run-level deduplication and never was. That job belongs
        to the unit fingerprints: a repeated review finds each unit's stored
        result and reuses it BEFORE any dispatch happens. What the id must do is
        keep two different dispatches apart — and the old material could not,
        because a developer who fixes what a review found and asks again sends
        the same anchors and the same count.

        ## Order

        Group digests are SORTED before joining, and a group's units with them:
        a dict or a set upstream can reorder without changing the question, and
        an order-sensitive id would turn that into a second full run — every
        group judged again, model time spent for nothing. The count survives so
        a subset cannot collide with its superset.
        """
        import hashlib

        def _digest(group: ReviewGroupInput) -> str:
            unit_material = sorted(
                f"{u.operation}\x1f{u.path}\x1f{u.hunks}" for u in group.units
            )
            # The MODEL is part of the question since it travels with the group
            # (2026-09-22): the same diff judged by two reviewers is two dispatches,
            # and colliding would refuse the second as "already running".
            material = "\x1e".join(
                [
                    group.anchor, group.model, *sorted(group.rules),
                    # By NAME since contract v10: a name is a rule's identity, so an
                    # edited rule is a different question, exactly as its body was.
                    *sorted(group.rule_refs), *unit_material,
                ],
            )
            return hashlib.sha256(material.encode("utf-8")).hexdigest()

        # The ADDRESS is part of the question, not decoration on it. The same
        # diff read at two different pairs of ends is two different reviews — the
        # reviewer stands in a different tree and can reach different code — so
        # folding the address in keeps the second dispatch from colliding with
        # the first while the first is still running, which is the only thing
        # this id decides.
        joined = (
            "|".join(sorted(_digest(g) for g in groups))
            + f"#{len(groups)}"
            + "\x1d".join(
                ["", address.project_id, address.repo_id,
                 address.base_sha, address.head_sha],
            )
        )
        return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:24]




def _judgement(outcome: ReviewGroupOutcome, *, sent: ReviewGroupInput) -> GroupJudgement:
    """One group's outcome as the run reads it: the reply out of the worker's envelope.

    The host worker answers in the v10 envelope (`wrap_review_answer`): the reply
    verbatim, the models its CLI's endpoint said answered (ADR-166), and how many rule
    bodies reached its prompt (ADR-169). This is the one place review-service opens it —
    the reply goes on to be read exactly as before, and who answered rides beside it to
    the ledger.

    A reply outside the envelope fails ITS group by name, never reads as "nobody named a
    model": a worker older than the envelope refuses a newer group before running it, so a
    bare reply means the halves disagree. One group's broken envelope costs one group.

    And a group whose worker read FEWER rules than it was sent fails too: its units are
    signed with rules its model never read, and accepting the answer would store a review
    that read less than it claims — the per-group form of the echo `rules_restored` gave
    the whole run.
    """
    if outcome.reason:
        return GroupJudgement(reason=outcome.reason)
    try:
        answer = unwrap_review_answer(outcome.reply)
    except ReviewAnswerEnvelopeError as exc:
        logger.warning("review group %r came back outside the envelope: %s", outcome.anchor, exc)
        return GroupJudgement(reason=str(exc))
    expected = len(sent.rules) + len(sent.rule_refs)
    if answer.rules_read != expected:
        logger.warning(
            "review group %r read %d of the %d rule(s) it was sent; its answer is refused",
            outcome.anchor, answer.rules_read, expected,
        )
        return GroupJudgement(reason=(
            f"the reviewer read {answer.rules_read} of the {expected} rule(s) this group "
            f"was sent, so its units cannot be recorded as reviewed against the rules they "
            f"are signed with. Nothing from this group was kept. Next step: run the review "
            f"again; if it repeats, the host worker is not reading the staged rule bodies "
            f"(review-rules under its clones directory)"
        ))
    return GroupJudgement(reply=answer.reply, answered_by=answer.answered_by)


__all__ = ["REVIEW_DISPATCH_CAP_BYTES", "WORKFLOW_NAME", "TemporalGroupJudge"]
