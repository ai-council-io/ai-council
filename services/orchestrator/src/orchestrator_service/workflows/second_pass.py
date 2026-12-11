"""Dispatching the second pass to the host worker — and refusing to lose the reason.

The caller side of ``run_second_pass``, block B6's model half. One ask, one model
call, one outcome — simpler than `review_groups` in shape and stricter in what it
may return.

## Why this workflow never raises, and why that matters MORE here

`review_groups` never raises so that one dead group cannot take a run's other
answers with it. This one never raises for a sharper reason: the caller turns
whatever comes back into a `SecondPassVerdict`, and an EXCEPTION would have to be
turned into something — and the tempting something is an empty verdict.

`review_service.domain.second_pass.apply_second_pass` reads an empty verdict with
no reason as **PERFORMED, nothing to remove**, which is the one state that lets a
run be published into somebody else's merge request with no person confirming
each comment. So "the pass failed" must arrive as a SENTENCE, never as an
absence, and this workflow is the first layer that can tell the difference
between the two.

## The two failures that must not share a sentence

Identical to `review_groups`, and read through the same rule (`is_unreached`, in
`out_of_band`, where the pickup bound that produces the failure lives)::

    nobody picked it up   the host agent-job-worker is not running. NOTHING was
                          re-checked, and re-running helps only once somebody
                          starts it.
    the pass failed       a worker took it and no usable answer came back.
                          Re-running is the right response.

## Failure mode, chosen rather than defaulted (ADR-047 rule 4)

``failure_exception_types=[workflow.NondeterminismError]`` — fail fast. This
execution holds no durable state a worker rollback could resume: the reply is
either already returned to the caller or lost, and the caller can simply ask
again. A zombie retrying its task once a minute forever would be strictly worse
than a loud failure, and its cost here is not merely noise — a review run waiting
on a workflow that will never answer looks like a slow review.

Nothing is gated on `workflow.patched` because this workflow is NEW: there are no
histories recorded by older code, so there is no old branch for a replay to take.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_budgets import SECOND_PASS_BUDGET_SECONDS
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        SecondPassInput,
    )
    from ai_council_shared.workflows.second_pass import SecondPassOutcome

    from orchestrator_service.failure_messages import activity_reason
    from orchestrator_service.workflows.out_of_band import (
        execute_out_of_band_activity,
        is_unreached,
    )

#: Temporal's allowance for the pass. DERIVED from the op's shared budget rather
#: than written as its own number: the activity's own `run_agent` cap IS that
#: budget, and this must sit above it so Temporal never kills a judge that is
#: about to answer. Two literals are two caps, and they drift.
_PASS_TIMEOUT = timedelta(seconds=SECOND_PASS_BUDGET_SECONDS + 30)

#: The activity self-corrects once inside its own budget, so a Temporal retry
#: here would buy a third model pass over an ask that already failed twice. And
#: this pass is optional by construction — a run whose second pass did not happen
#: is publishable with a person's confirmation, which is a working outcome rather
#: than a broken one.
_PASS_RETRY = RetryPolicy(maximum_attempts=1)

#: What a pass nobody took means for THIS run, appended to the shared sentence that says
#: whose worker is missing (`out_of_band.unreached_reason`). Kept apart from every other
#: reason because it is the only one re-running cannot fix.
UNREACHED_CONSEQUENCE = (
    "so no finding was re-checked against the change and every one of them stands "
    "unconfirmed"
)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class SecondPassWorkflow:
    """Re-check one run's findings against its change, or say why that did not happen."""

    @workflow.run
    async def run(self, inp: SecondPassInput) -> SecondPassOutcome:
        try:
            reply = await execute_out_of_band_activity(
                "run_second_pass",
                args=[inp],
                task_queue=AGENT_JOB_QUEUE,
                start_to_close_timeout=_PASS_TIMEOUT,
                retry_policy=_PASS_RETRY,
                result_type=str,
            )
        except Exception as exc:  # noqa: BLE001 — every failure is one answer
            if is_unreached(exc):
                # Whose worker is missing comes from the dispatch helper, which knows the
                # queue; what that cost THIS run is the one thing said here.
                return SecondPassOutcome(
                    reason=f"{activity_reason(exc)}, {UNREACHED_CONSEQUENCE}",
                )
            # The activity's OWN sentence, never Temporal's wrapper:
            # `str(ActivityError)` reads "Activity task failed", which tells the
            # reader that something failed and nothing about what.
            return SecondPassOutcome(
                reason=f"the second pass did not produce an answer: "
                       f"{activity_reason(exc)}",
            )

        if not reply.strip():
            # An empty reply must not become an empty VERDICT. The activity's
            # validator already refuses empty text, so reaching here means
            # something below it changed — and the safe reading of "I do not know
            # what happened" is that the pass did not happen.
            return SecondPassOutcome(
                reason="the second pass returned an empty reply, which is not a "
                       "verdict that nothing needed removing",
            )
        return SecondPassOutcome(reply=reply)


__all__ = ["UNREACHED_CONSEQUENCE", "SecondPassWorkflow"]
