"""Reading the material of a few files, on the side that holds git.

The second ask of the branch road. `ReviewChangeWorkflow` answered which files
differ; this answers what changed inside the ones review-service came back for —
the files of the groups whose replies produced findings, which is the only place
the material is needed, because a finding has to be placed on a line.

## Why this is a second workflow rather than a second branch of the first

The two asks happen at different moments and are about different things. The
first runs before a run is planned and is about EVERY file; this one runs after
the model has answered and is about a handful. Folding them into one workflow
would mean an input with a mode field, a caller that must set it, and a default
that decides for every caller who does not — and the default would have to be one
of the two, silently. Two workflows have two names, and a name is never unset.

The cost is a second prologue: this stands the material up again rather than
trusting that the first ask's clone survived. That is deliberate. The clone lives
on a volume shared with every project's analysis, minutes have passed while a
model was thinking, and a read that assumed the tree was still there would fail
with git's own confusion — a commit "not found" in a repository that has it —
instead of the prologue's named cause.

## Errors are DATA here, for the sibling's reason

The caller awaits this workflow FOR the answer, so a raise arrives as Temporal's
"Workflow task failed" with the real sentence one unwrap away, and whatever
reports the run then names the transport where the cause belongs. Every refusal
comes back as a :class:`ReviewHunksMeasurement` with a non-empty ``reason``, and
the empty reason is what separates "these files hold nothing showable" from
"nothing was read".

## Replay

New workflow, no recorded history, so ADR-047's gating question does not arise
yet. It fails fast on nondeterminism (rule 4) because it holds no durable state a
worker rollback could resume: the read is cheap, idempotent and re-run for free,
and a zombie retrying its task once a minute forever is strictly worse than a
loud failure.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.workflows.review_change import (
        ReviewHunksInput,
        ReviewHunksMeasurement,
    )

    from orchestrator_service.activities.review_hunks import (
        MEASURE_REVIEW_HUNKS_START_TO_CLOSE_SECONDS,
    )
    from orchestrator_service.failure_messages import activity_reason
    from orchestrator_service.workflows.review_prologue import (
        MATERIAL_RETRY,
        stand_up_material,
    )


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ReviewHunksWorkflow:
    """The material of the files asked for, or the reason none was read."""

    @workflow.run
    async def run(self, inp: ReviewHunksInput) -> ReviewHunksMeasurement:
        address = inp.address
        if not address.wants_a_checkout:
            # Its OWN cause, not the prologue's "one end only": an addressless
            # request names no project, so there is no tree to stand in. Reachable
            # from a default-constructed input, which is also what a garbled
            # payload decodes to.
            return ReviewHunksMeasurement(reason=(
                "this read named no project, so Council has no repository to "
                "open and nothing to compare. No material was read. Next step: "
                "send the project and repository the review is about"
            ))

        if not inp.files:
            # Answered BEFORE the prologue, and that ordering is the point: a
            # run whose groups all came back clean asks for nothing, which is
            # the healthy outcome. Standing a clone up to read nothing would
            # spend a fetch on the best case, and an empty pathspec would then
            # read the WHOLE diff, since git treats `--` with nothing after it
            # as no limit at all.
            return ReviewHunksMeasurement()

        refusal, _identity = await stand_up_material(address)
        if refusal:
            # VERBATIM. The prologue's sentences each name who repairs the
            # cause; completing or summarising one here would word somebody
            # else's problem.
            return ReviewHunksMeasurement(reason=refusal)

        try:
            return await workflow.execute_activity(
                "measure_review_hunks",
                args=[
                    address.project_id,
                    address.repo_id,
                    address.base_sha,
                    address.head_sha,
                    inp.files,
                ],
                start_to_close_timeout=timedelta(
                    seconds=MEASURE_REVIEW_HUNKS_START_TO_CLOSE_SECONDS,
                ),
                retry_policy=MATERIAL_RETRY,
                result_type=ReviewHunksMeasurement,
            )
        except ActivityError as exc:
            # The activity answers a git failure with DATA, so reaching here
            # means it could not answer at all — it crashed, or outlived its
            # three attempts. Still not worth raising: the caller wants a reason
            # against the files it asked about, not a transport status.
            return ReviewHunksMeasurement(reason=(
                f"Council could not read the material of this review: "
                f"{activity_reason(exc)}. No material was read, so no finding "
                f"could be placed. Next step: check that the orchestrator is "
                f"healthy, then run the review again"
            ))


__all__ = ["ReviewHunksWorkflow"]
