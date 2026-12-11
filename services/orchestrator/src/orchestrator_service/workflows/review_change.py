"""Measuring what a review would cover, on the side that holds git.

review-service plans a run and has neither git nor the ``/clones`` volume;
the orchestrator has both. So review-service sends an ADDRESS — a project, a
repository and two commits — and this workflow answers with the files that
differ between those two ends and the identity of each file's reviewed content.

## Why the measurement moved here rather than the material moving there

The alternative was to keep planning where it is and ship the diff to it. A
change of five hundred files is roughly a megabyte and a half of diff against
about thirty kilobytes of paths, and a Temporal payload on this stand is bounded
at a measured 2 MiB — so the large thing crossed a hop for the sake of a small
answer, and would eventually have stopped crossing at all. This turns it around,
and the return leg carries no hunks for exactly the same reason it was worth
turning around. The reviewer reads the tree it already stands in;
`ReviewHunksWorkflow` answers for the groups that found something, once
review-service knows which those are. The measurement and its probes:
`ai_council_shared.workflows.review_change`.

## Errors are DATA here, and that is not a courtesy to the caller

Nothing about a measurement is worth raising for. The caller awaits this
workflow FOR the answer, and a raise arrives as Temporal's own "Workflow task
failed" with the real sentence one unwrap away — so whatever reports the run
names the transport where the cause belongs. Every refusal therefore comes back
as a :class:`ReviewChangeMeasurement` whose ``reason`` is non-empty, and the
empty ``reason`` is what separates "the two ends do not differ" from "nothing
was read".

## The prologue is SHARED, and the mint deliberately is not

:func:`stand_up_material` is the same code the sighted review runs, so the eight
causes of refusal are worded once. This road does not mint the graph token: a
measurement opens no knowledge base, and minting for it would write a credential
into a history — plain JSON, no payload codec — that nothing in the run reads.

## Replay

New workflow, no recorded history, so ADR-047's gating question does not arise
yet. It fails fast on nondeterminism (rule 4) because it holds no durable state
a worker rollback could resume: the measurement is cheap, idempotent and re-run
for free, and a zombie retrying its task once a minute forever would be strictly
worse than a loud failure.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.workflows.review_change import (
        ReviewChangeInput,
        ReviewChangeMeasurement,
    )

    from orchestrator_service.activities.review_change import (
        MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS,
    )
    from orchestrator_service.failure_messages import activity_reason
    from orchestrator_service.workflows.review_prologue import (
        MATERIAL_RETRY,
        stand_up_material,
        stand_up_material_at_fork,
    )


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ReviewChangeWorkflow:
    """The files a review would cover, or the reason none could be named."""

    @workflow.run
    async def run(self, inp: ReviewChangeInput) -> ReviewChangeMeasurement:
        address = inp.address
        if not address.wants_a_checkout:
            # Its OWN cause, not the prologue's "one end only": an addressless
            # request names no project, so there is no tree to stand in and no
            # owner to fetch as. Reachable from a default-constructed input,
            # which is also what a garbled payload decodes to.
            return ReviewChangeMeasurement(
                base_sha=address.base_sha,
                head_sha=address.head_sha,
                reason=(
                    "this measurement named no project, so Council has no "
                    "repository to open and nothing to compare. Nothing was "
                    "measured. Next step: send the project and repository the "
                    "review is about"
                ),
            )

        # The branch's OWN change is measured from where it left the base line (ADR-169);
        # an input written before that question measures the two ends it names, exactly
        # as it was recorded doing.
        fork: dict[str, str] = {}
        if inp.measure_from_fork:
            refusal, _identity, fork = await stand_up_material_at_fork(address)
        else:
            refusal, _identity = await stand_up_material(address)
        if refusal:
            # VERBATIM, and the ends echoed with it. The prologue's sentences
            # each name who repairs the cause; completing or summarising one
            # here would word somebody else's problem. The ends travel because
            # a refusal with empty ones is indistinguishable from a refusal
            # about a different line.
            return ReviewChangeMeasurement(
                base_sha=address.base_sha,
                head_sha=address.head_sha,
                reason=refusal,
            )
        base = fork.get("fork_sha") or address.base_sha

        try:
            measured = await workflow.execute_activity(
                "measure_review_change",
                args=[
                    address.project_id,
                    address.repo_id,
                    base,
                    address.head_sha,
                ],
                start_to_close_timeout=timedelta(
                    seconds=MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS,
                ),
                retry_policy=MATERIAL_RETRY,
                result_type=ReviewChangeMeasurement,
            )
        except ActivityError as exc:
            # The activity answers a git failure with DATA, so reaching here
            # means it could not answer at all — it crashed, or it outlived its
            # three attempts. Still not worth raising: the caller wants a reason
            # against the line it asked about, not a transport status.
            return ReviewChangeMeasurement(
                base_sha=address.base_sha,
                head_sha=address.head_sha,
                reason=(
                    f"Council could not measure what this review covers: "
                    f"{activity_reason(exc)}. Nothing was measured. Next step: "
                    f"check that the orchestrator is healthy, then run the "
                    f"review again"
                ),
            )
        if fork:
            # Stamped here, in the one place that knows both: what was sent, and the fork it
            # was measured from. `base_sha` is the fork — what the file list is true of.
            measured.base_line_sha = address.base_sha
            measured.merged_at = fork.get("merged_at", "")
        return measured


__all__ = ["ReviewChangeWorkflow"]
