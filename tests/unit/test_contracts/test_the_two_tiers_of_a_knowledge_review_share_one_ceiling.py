"""One knowledge review spends two tiers, and the activity's ceiling is their SUM — as an object.

KR-8 put a SHORT CALL in front of the agent inside the one `run_knowledge_review` activity: tier 1
is one toolless model over material the worker assembled, tier 2 the agent in the line's checkout,
asked only about the code tasks tier 1 escalated. So the activity can now spend
`KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS` AND `KNOWLEDGE_REVIEW_BUDGET_SECONDS`, one after the other,
and Temporal's `start_to_close` must sit above both together.

Written in the shape of `test_the_review_budget_has_one_source_across_four_layers.py`, for the same
reason: the assertions are IDENTITY (`is`), never equality. Three literals that agree today pass an
equality check forever and drift the first time one of them is edited — and the shortest cap in a
path wins silently, naming the layer that fired rather than the work that ran (ADR-115, the
convention on a budgeted call's own transport deadline).

## What this does NOT check

Whether the short call's budget is enough, or 1 200 s for the agent. The VALUES belong to a
measurement, and they have already moved once: the first estimate read the short call as costing
"seconds of wall clock" and set 240, and the first live window (2026-10-21) measured 60.1, 98.1 and
221.0 s, which cost a self-correction its time. The number is now 480 and its reasoning sits at the
constant. This file only holds that no LAYER carries a number of its own.
"""

from __future__ import annotations

import inspect
from datetime import timedelta

from ai_council_shared.agent_budgets import (
    KNOWLEDGE_REVIEW_BUDGET_SECONDS,
    KNOWLEDGE_REVIEW_RUN_SECONDS,
    KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS,
)

#: The margin the workflow keeps above the run's own ceiling, so the JOB's clock fires first and the
#: record names the model that ran out of time rather than Temporal.
_MARGIN_MAX_S = 60


def test_the_run_ceiling_is_the_two_tiers_added_up() -> None:
    """Layer 0. The ceiling is composed, not restated: it cannot drift from either tier."""
    assert KNOWLEDGE_REVIEW_RUN_SECONDS == (
        KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS + KNOWLEDGE_REVIEW_BUDGET_SECONDS
    ), "the run ceiling is a literal of its own; one tier's change would not move it"
    assert KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS > 0
    assert KNOWLEDGE_REVIEW_RUN_SECONDS > KNOWLEDGE_REVIEW_BUDGET_SECONDS


def test_each_tier_of_the_activity_spends_its_own_shared_budget() -> None:
    """Layer 1. The two clocks the host activity gives the model are the shared objects."""
    from agent_job_worker.activities import knowledge_review

    assert knowledge_review.SHORT_CALL_SECONDS is KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS
    assert knowledge_review.AGENT_TIER_SECONDS is KNOWLEDGE_REVIEW_BUDGET_SECONDS


def test_the_workflow_allowance_sits_above_both_tiers_together() -> None:
    """Layer 2. Temporal must not kill a run that has just moved from tier 1 to tier 2.

    The RELATIONSHIP is pinned, not the margin: before KR-8 this allowance was derived from the
    agent tier alone, so a run that spent its short call first would have been cut by Temporal with
    four minutes of the agent's own budget still unspent — and the record would say "cancelled"
    where it should name the model that ran out of time.
    """
    from orchestrator_service.workflows import knowledge_review as workflow

    assert timedelta(seconds=KNOWLEDGE_REVIEW_RUN_SECONDS) < workflow._REVIEW_TIMEOUT, (
        "the activity's Temporal cap does not outlive both tiers together"
    )
    assert workflow._REVIEW_TIMEOUT.total_seconds() - KNOWLEDGE_REVIEW_RUN_SECONDS <= _MARGIN_MAX_S, (
        "the margin above the run's own ceiling grew past a minute; the job's clock is meant to "
        "fire first, not Temporal's, and a wide margin hides a tier that overran"
    )


def test_the_workflow_reads_the_run_ceiling_rather_than_restating_the_arithmetic() -> None:
    """Layer 2, the half an equality check cannot see.

    A workflow that wrote `240 + 1200 + 30` would pass the assertion above and stop moving the day
    either tier changes. So the source is read: the module must name the shared constant and must
    not add the tiers up a second time.
    """
    from orchestrator_service.workflows import knowledge_review as workflow

    source = inspect.getsource(workflow)
    assert "KNOWLEDGE_REVIEW_RUN_SECONDS" in source, (
        "the workflow does not name the run ceiling; its allowance is a number of its own"
    )
    assert "KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS" not in source, (
        "the workflow adds the tiers up itself — that is the second place the sum lives"
    )
