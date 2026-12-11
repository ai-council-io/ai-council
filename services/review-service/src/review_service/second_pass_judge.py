"""Handing a run's findings to the second-pass judge, through Temporal.

`domain.run.run_review` takes a ``second_pass`` callable and holds no opinion
about how the findings are re-checked. This is the one implementation of it, and
everything transport-shaped lives here so the domain can be exercised at full
fidelity with no Temporal server anywhere near it — the same split, and the same
reason, as `group_judge.TemporalGroupJudge`.

## The one rule this module exists to keep

**A pass that did not happen must never arrive as a pass that removed nothing.**

`domain.second_pass.apply_second_pass` reads an empty verdict with no reason as
PERFORMED — the single state that lets a run be published into somebody else's
merge request with no person confirming each comment. So every failure on this
road, transport included, becomes an ``unreadable_reason``: a sentence, never an
absence. This class therefore never raises and never returns a bare
`SecondPassVerdict()` for anything that went wrong.

The failure that would be easiest to write and worst to ship is the empty
`except` returning an empty verdict. It reads as defensive; it converts every
outage into a clean bill of health.

## Why review-service starts the workflow itself

Same as the first pass: the orchestrator OWNS the workflow, it does not own every
caller of one. The workflow is started BY NAME, review-service does not import
the orchestrator package and the orchestrator does not import this one, and what
crosses is a shared dataclass and a string.

## The empty ask is answered here, without a model

A run with no findings has nothing to re-check, and its pass is COMPLETE rather
than skipped: there is no comment a diff line could refute, so the answer cannot
depend on a model and asking one would spend a run to be told so. It is reported
as a performed pass that removed nothing, which is what it is.

That is deliberately not a `reason`: a reason here would say the pass failed on a
run where nothing could fail, and would then require a person to confirm each of
zero comments before publishing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT, SECOND_PASS_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import JudgedFinding, SecondPassInput
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.second_pass import SecondPassOutcome
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.exceptions import WorkflowAlreadyStartedError

from review_service.domain.anchoring import Hunk
from review_service.domain.finding import ReviewFinding, no_place_because
from review_service.domain.second_pass import SecondPassVerdict
from review_service.domain.second_pass_reply import read_second_pass_reply
from review_service.run_progress import current_progress
from review_service.temporal_walls import result_refused, start_refused_at

logger = logging.getLogger(__name__)

#: Started by NAME — no compile-time coupling in either direction.
WORKFLOW_NAME = "SecondPassWorkflow"

#: A liveness bound on the whole dispatch, above the workflow's own cap so the
#: workflow's specific answer wins the race against a bare transport timeout. It
#: is DERIVED from the op's budget rather than written as its own number.
_WAIT_SECONDS = SECOND_PASS_BUDGET_SECONDS + 60

#: The heaviest ask one part of the pass is sent with, weighed as Temporal carries it
#: (`temporal_wire.wire_bytes`). Well under the 2 MiB start wall, and sized for the model as much
#: as for Temporal: an ask is a prompt, and a quarter of a megabyte of diff is already more than
#: a judge reads well. big-crm's own change of PROJ-10387 (75 309 bytes of diff) fits with room, so
#: an ordinary run is still the single ask it always was (ADR-169).
SECOND_PASS_ASK_CAP_BYTES = 256 * 1024

#: The most findings one part asks about. A list the judge numbers and answers by number: past a
#: few dozen, a model's count drifts and the reader refuses the whole reply as miscounted.
SECOND_PASS_FINDINGS_PER_ASK = 30


def _location(finding: ReviewFinding) -> str:
    """Where this comment points, in words rather than in a zero.

    A finding legitimately has no place — its quote could not be placed — and the judge
    is told WHY, in the cause's own sentence (`no_place_because`), rather than shown a
    path with a line number of 0. Until ADR-171 it was told "about the change as a
    whole" for all four causes, and a quote of a removed line is not that.
    """
    if not finding.places:
        return f"(no place: {no_place_because(finding)})"
    return ", ".join(
        f"{p.file_path}:{p.line}" if p.line is not None else p.file_path
        for p in finding.places
    )


def _render_hunks(hunks: Sequence[Hunk]) -> str:
    """The change as one text, grouped by file, in the order it was given.

    The judge's only ground is a line of this text, and `appears_in_change` later
    checks its quote against the SAME hunks — so what is rendered here and what is
    verified there come from one object rather than from two assemblies that must
    agree.
    """
    by_file: dict[str, list[Hunk]] = {}
    for hunk in hunks:
        by_file.setdefault(hunk.file_path, []).append(hunk)
    return "\n\n".join(
        f"--- {path} ---\n"
        + "\n\n".join("\n".join(h.lines) for h in file_hunks)
        for path, file_hunks in by_file.items()
    )


def _failure_reason(exc: BaseException, *, count: int, run_id: str) -> str:
    """Why the pass did not happen, by its CAUSE — a size wall is not an unreachable model.

    Both of Temporal's walls are the server's refusal of a message, not a fault of the model,
    the queue or the worker, and a reader sent to check those would find all three healthy
    (`review_service.temporal_walls`). Every sentence ends in the same consequence, because it is
    the one that matters downstream: these comments stand UNCHECKED.
    """
    wall = start_refused_at(exc)
    if wall is not None:
        logger.warning(
            "second-pass dispatch %s for %d finding(s) was refused by Temporal at its %s wall; "
            "nothing was started", run_id, count, wall.size,
        )
        return (
            f"the second pass was never started: Temporal refused its ask at its {wall.size} "
            f"wall — the {count} comment(s) and the diff they point at travel in one message. "
            f"Nothing was judged and no model was called, so these comments stand unchecked. "
            f"Root cause: the ask is over {wall.knob} (the Temporal 1.29.7 default; nothing in "
            f"this deployment sets it). Next step: confirm each comment by hand before "
            f"publishing it"
        )
    if result_refused(exc):
        logger.warning(
            "second-pass dispatch %s judged %d finding(s) and could not return the verdict: "
            "the result is over Temporal's payload ceiling", run_id, count,
        )
        return (
            f"the second pass judged these comments and its answer could not be returned: "
            f"Temporal refused the workflow's result as larger than its payload ceiling and "
            f"terminated the run (dispatch {run_id}). The model's time is spent and nothing was "
            f"kept, so these comments stand unchecked. Root cause: the verdict is over "
            f"`limit.blobSize.error` (2 MiB by default on Temporal 1.29.7). Next step: confirm "
            f"each comment by hand before publishing it"
        )
    logger.warning(
        "second-pass dispatch failed for %d finding(s), run=%s", count, run_id, exc_info=True,
    )
    return f"the second pass could not reach the model: {exc}"


@dataclass(frozen=True)
class _Part:
    """One ask of the pass: which of the run's findings it carries, and the material it shows."""

    #: The run's own indices of the findings this part asks about, in the order they are
    #: numbered in the ask (1.. within the part).
    indices: tuple[int, ...]
    ask: SecondPassInput
    #: The hunks rendered into the ask — what a refutation's quote is checked against.
    hunks: tuple[Hunk, ...]


def _plan_parts(
    findings: Sequence[ReviewFinding], hunks: Sequence[Hunk],
) -> tuple[list[_Part], dict[int, str]]:
    """The parts the pass is asked in, and the findings no part could carry, with why.

    Packed in the order of the diff, so findings on one file share a part and its material is
    carried once. Each part is weighed as it grows — every finding and every file at its weight
    on the wire, the list separators counted — so a part closes before its ask could pass
    `SECOND_PASS_ASK_CAP_BYTES`, then fills with the rest of the diff while that still fits.
    """
    by_file: dict[str, list[Hunk]] = {}
    for hunk in hunks:
        by_file.setdefault(hunk.file_path, []).append(hunk)
    position = {path: n for n, path in enumerate(by_file)}
    file_weight = {
        # Rendered alone, as JSON text; +4 for the blank line joining it to its neighbours.
        path: len(json.dumps(_render_hunks(items))) + 4 for path, items in by_file.items()
    }
    judged = [
        JudgedFinding(
            number=0, location=_location(f), comment=f.judgement, reasoning=f.reasoning,
        )
        for f in findings
    ]
    # +3: the list separator, and a part number of up to two more digits than the "0" weighed.
    finding_weight = [wire_bytes(j) + 3 for j in judged]
    frame = wire_bytes(SecondPassInput(findings=[], hunks=""))
    own = [
        {p.file_path for p in f.places if p.file_path in by_file} for f in findings
    ]

    parts: list[_Part] = []
    unaskable: dict[int, str] = {}
    order = sorted(
        range(len(findings)),
        key=lambda i: min((position[p] for p in own[i]), default=len(position)),
    )
    current: list[int] = []
    files: set[str] = set()
    used = frame

    def close() -> None:
        if not current:
            return
        room = SECOND_PASS_ASK_CAP_BYTES - used
        shown = set(files)
        for path in by_file:
            if path not in shown and file_weight[path] <= room:
                shown.add(path)
                room -= file_weight[path]
        part_hunks = tuple(h for h in hunks if h.file_path in shown)
        rendered = _render_hunks(part_hunks)
        if not rendered.strip():
            # The judge's only ground is a diff line. With no diff, a PERFORMED verdict
            # would be a check that could not have found anything.
            for index in current:
                unaskable[index] = (
                    "the second pass had no change to judge against, so no comment "
                    "could be re-checked"
                )
            return
        parts.append(_Part(
            indices=tuple(current),
            ask=SecondPassInput(
                findings=[
                    dataclasses.replace(judged[index], number=n + 1)
                    for n, index in enumerate(current)
                ],
                hunks=rendered,
            ),
            hunks=part_hunks,
        ))

    for index in order:
        alone = frame + finding_weight[index] + sum(file_weight[p] for p in own[index])
        if alone > SECOND_PASS_ASK_CAP_BYTES:
            unaskable[index] = (
                f"the material of {', '.join(sorted(own[index]))} alone weighs more than one "
                f"ask of the second pass may carry ({alone} of {SECOND_PASS_ASK_CAP_BYTES} "
                f"bytes), so the comment on it was not checked"
            )
            continue
        added = own[index] - files
        cost = finding_weight[index] + sum(file_weight[p] for p in added)
        if current and (
            len(current) >= SECOND_PASS_FINDINGS_PER_ASK
            or used + cost > SECOND_PASS_ASK_CAP_BYTES
        ):
            close()
            current, files, used = [], set(), frame
            added = own[index]
            cost = finding_weight[index] + sum(file_weight[p] for p in added)
        current.append(index)
        files |= added
        used += cost
    close()
    return parts, unaskable


def _merged(
    total: int,
    parts: Sequence[_Part],
    answers: Sequence[SecondPassVerdict],
    unaskable: dict[int, str],
) -> SecondPassVerdict:
    """The parts' verdicts as the run's: refutations mapped back to the run's indices, and what
    no part could judge named — never a clean verdict over a finding nobody checked."""
    refuted: set[int] = set()
    unchecked: set[int] = set(unaskable)
    reasons: list[str] = list(dict.fromkeys(unaskable.values()))
    for part, answer in zip(parts, answers, strict=True):
        if answer.unreadable_reason:
            unchecked.update(part.indices)
            reasons.append(answer.unreadable_reason)
            continue
        refuted.update(part.indices[local] for local in answer.refuted)
    if not unchecked:
        return SecondPassVerdict(refuted=frozenset(refuted))
    distinct = list(dict.fromkeys(reasons))
    said = "; ".join(distinct[:3]) + (
        f"; and {len(distinct) - 3} more reason(s)" if len(distinct) > 3 else ""
    )
    if not refuted and len(unchecked) == total:
        # Nothing was judged at all: the whole-pass refusal every failure was before parts.
        return SecondPassVerdict(unreadable_reason=said)
    return SecondPassVerdict(
        refuted=frozenset(refuted), unchecked=frozenset(unchecked), unreadable_reason=said,
    )


class TemporalSecondPassJudge:
    """A ``run_review`` second-pass judge backed by ``SecondPassWorkflow``.

    The client connects LAZILY and is kept, following `TemporalGroupJudge`: a
    service that connects in its constructor cannot start when Temporal is down,
    and this one must not be able to stop review-service from serving reads.
    """

    def __init__(
        self, *, host: str, namespace: str, task_queue: str,
        run_id_prefix: str = "second-pass-",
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
        self, findings: Sequence[ReviewFinding], hunks: Sequence[Hunk],
    ) -> SecondPassVerdict:
        """Re-check ``findings`` against ``hunks``, or say why that did not happen.

        Never raises. See the module docstring: an exception here would have to be
        turned into a verdict by the caller, and the tempting conversion is the
        empty one — which means "checked, nothing wrong".

        Asked in PARTS (ADR-169), each no heavier than `SECOND_PASS_ASK_CAP_BYTES` and no
        longer than `SECOND_PASS_FINDINGS_PER_ASK`: its findings' own files first, then as much
        of the rest of the change as fits — the line that refutes a finding is often in another
        file, which is why an ordinary run, whose whole diff fits, is still ONE ask. Parts run
        at most `REVIEW_CALLS_IN_FLIGHT` at a time. A part that fails, or a finding whose own
        material alone is over the cap, leaves those findings UNCHECKED by name; what the other
        parts refuted stands.
        """
        if not findings:
            # A complete pass over nothing, not a skipped one. See the module
            # docstring: no model can change the answer, so asking one would
            # spend a run to be told what is already known.
            return SecondPassVerdict()

        parts, unaskable = _plan_parts(findings, hunks)
        slots = asyncio.Semaphore(REVIEW_CALLS_IN_FLIGHT)
        # The run's calls go on past the reviewer's: the pass's asks join the count.
        progress = current_progress()
        if progress is not None:
            progress.planned(len(parts))

        async def ask(part: _Part) -> SecondPassVerdict:
            async with slots:
                verdict = await self._ask(part)
            if progress is not None:
                progress.answered(1)
            return verdict

        answers = await asyncio.gather(*(ask(part) for part in parts))
        return _merged(len(findings), parts, answers, unaskable)

    async def _ask(self, part: _Part) -> SecondPassVerdict:
        """ONE part, as one `SecondPassWorkflow` execution; a failure is a verdict with a reason."""
        run_id = f"{self._prefix}{self._suffix(part.ask)}"
        try:
            client = await self._get_client()
            outcome = await asyncio.wait_for(
                client.execute_workflow(
                    WORKFLOW_NAME, part.ask,
                    id=run_id,
                    task_queue=self._task_queue,
                    result_type=SecondPassOutcome,
                ),
                timeout=_WAIT_SECONDS,
            )
        except WorkflowAlreadyStartedError:
            # NOT the generic failure below. The id is derived from what is
            # asked, so an identical dispatch arriving while the first is still
            # working lands on the same id and Temporal refuses it. Reporting
            # that as "could not reach the model" sends the reader to check
            # Temporal and the vendor CLI for a system doing what they asked.
            logger.info(
                "second-pass dispatch %s is already in flight; the duplicate was "
                "refused rather than run twice", run_id,
            )
            return SecondPassVerdict(unreadable_reason=(
                f"this exact second pass is already running (dispatch {run_id}); "
                "nothing was judged twice, and these comments stand unchecked "
                "until it finishes"
            ))
        except Exception as exc:  # noqa: BLE001 — every failure is one answer
            return SecondPassVerdict(
                unreadable_reason=_failure_reason(exc, count=len(part.indices), run_id=run_id),
            )

        if not outcome.judged:
            return SecondPassVerdict(unreadable_reason=outcome.reason)

        reading = read_second_pass_reply(
            outcome.reply, shown=len(part.indices), hunks=list(part.hunks),
        )
        if reading.ungrounded:
            # Logged rather than carried on the wire, and the module that decides
            # this says why. What a person needs is already visible: an
            # ungrounded refutation KEPT its comment, so the comment is in the
            # report rather than a counter about it.
            logger.info(
                "second pass: %d refutation(s) quoted a line that is not in the "
                "change; their comments were kept", reading.ungrounded,
            )
        return reading.verdict

    @staticmethod
    def _suffix(ask: SecondPassInput) -> str:
        """A stable id for this dispatch, derived from WHAT IS ASKED.

        Content, not a clock: a genuine retry reuses the id, so a double-clicked
        review does not pay for two model passes over the same question.

        What this id does NOT do is deduplicate a repeated pass — measured on the
        sibling dispatch: Temporal's default reuse policy refuses a duplicate only
        while the previous run is RUNNING, and a closed id starts fresh. Its job
        is to keep two DIFFERENT asks apart, which is why both halves of the ask
        are folded in: the same comments over a different diff, and different
        comments over the same diff, are two questions.
        """
        import hashlib

        material = "\x1e".join([
            *(f"{f.number}\x1f{f.location}\x1f{f.comment}\x1f{f.reasoning}"
              for f in ask.findings),
            ask.hunks,
        ])
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


__all__ = [
    "SECOND_PASS_ASK_CAP_BYTES",
    "SECOND_PASS_FINDINGS_PER_ASK",
    "WORKFLOW_NAME",
    "TemporalSecondPassJudge",
]
