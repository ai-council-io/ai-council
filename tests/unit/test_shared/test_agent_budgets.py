"""Tests for the one-shot agent op budget registry (agent_budgets.py).

The incident these pin (2026-08-06, task 50952b78 «Generate Message»
click): a commit-message draft over a 92 KB diff legitimately needed
more than 60 s, but every layer of the chain carried its own UNALIGNED
60 s cap — nginx ``proxy_read_timeout``, the rag-service dispatch
budget, the transport deadline on the same call. The browser saw a bare
504 while the LLM was still working.

The fix aligns the whole chain on ONE application budget per op (this
module), with every transport deadline derived via
``deadline_for_budget`` and the nginx scoped locations sitting above
the derived deadline. These tests lock the two invariants that keep
the chain aligned:

* every budget is positive and its DERIVED transport deadline outlives
  the budget itself (the server's timeout must fire first, so callers
  get the specific server error instead of a bare DEADLINE_EXCEEDED);
* the commit-message budget stays large enough for a real LLM draft
  over a big diff — the regression the incident actually was.
"""
from __future__ import annotations

from ai_council_shared.agent_budgets import (
    COMMIT_BUDGET_SECONDS,
    GET_DIFF_BUDGET_SECONDS,
    PRECOMMIT_CHECK_BUDGET_SECONDS,
    PUSH_BUDGET_SECONDS,
    SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
    SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
    all_agent_op_budgets,
)
from ai_council_shared.grpc_client import deadline_for_budget


class TestBudgetsAreSane:
    def test_every_budget_is_positive(self) -> None:
        for name, budget in all_agent_op_budgets().items():
            assert budget > 0, f"{name} must be a positive number of seconds"

    def test_derived_transport_outlives_every_budget(self) -> None:
        """budget + margin must win over the generic default floor, so the
        server-side wait_for is always the clock that fires first."""
        for name, budget in all_agent_op_budgets().items():
            deadline = deadline_for_budget(budget)
            assert deadline is not None, f"{name}: deadline vanished"
            assert deadline > budget, (
                f"{name}: transport deadline {deadline}s does not outlive "
                f"the {budget}s budget — the caller would be killed before "
                f"the server can answer"
            )


class TestIncidentRegression:
    def test_commit_message_budget_covers_a_real_llm_draft(self) -> None:
        """The observed failure: a draft over a 92 KB diff exceeded 60 s.
        Anything near that old value re-breaks «Generate Message»."""
        assert SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS >= 300

    def test_commit_budget_covers_gpg_and_hooks(self) -> None:
        assert COMMIT_BUDGET_SECONDS >= 120

    def test_precommit_budget_covers_a_test_suite(self) -> None:
        assert PRECOMMIT_CHECK_BUDGET_SECONDS >= 360

    def test_push_and_diff_budgets_present(self) -> None:
        assert PUSH_BUDGET_SECONDS >= 120
        assert GET_DIFF_BUDGET_SECONDS >= 30


class TestSuggestBranchNameLayersStayOrdered:
    """The «suggest branch name» click has three nested clocks, and all of
    them derive from the one budget so they cannot drift apart:

        agent activity run cap  =  budget
        workflow start_to_close >  budget   (Temporal must not kill a run
                                             that is about to finish)
        transport deadline      >  workflow (the caller must receive the
                                             activity's error, not its own
                                             timer)

    A raised budget that left any layer behind would reintroduce exactly
    the failure mode ``agent_budgets`` exists to prevent.
    """

    def test_activity_run_cap_is_the_budget(self) -> None:
        from agent_job_worker.activities.branch_name import (
            BRANCH_NAME_TIMEOUT_SECONDS,
        )

        assert BRANCH_NAME_TIMEOUT_SECONDS == SUGGEST_BRANCH_NAME_BUDGET_SECONDS

    def test_workflow_timeout_outlives_the_activity_cap(self) -> None:
        from orchestrator_service.workflows.suggest_branch_name import (
            _SUGGEST_TIMEOUT,
        )

        assert _SUGGEST_TIMEOUT.total_seconds() > SUGGEST_BRANCH_NAME_BUDGET_SECONDS

    def test_transport_deadline_outlives_the_workflow_timeout(self) -> None:
        from orchestrator_service.workflows.suggest_branch_name import (
            _SUGGEST_TIMEOUT,
        )

        deadline = deadline_for_budget(SUGGEST_BRANCH_NAME_BUDGET_SECONDS)
        assert deadline is not None
        assert deadline >= _SUGGEST_TIMEOUT.total_seconds()

    def test_servicer_fallback_matches_the_budget(self) -> None:
        """A caller that sends no budget must get the same allowance."""
        from orchestrator_service.servicer import (
            _DEFAULT_SUGGEST_BRANCH_BUDGET_S,
        )

        assert float(
            SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
        ) == _DEFAULT_SUGGEST_BRANCH_BUDGET_S
