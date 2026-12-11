"""The workflow puts back the rule bodies a review-service one release behind still hoists.

Since ADR-169 (contract v10) review-service names each group's rules and the workflow stages
their bodies; it hoists nothing. A review-service one release behind still lifts the bodies
every group shares into ``ReviewGroupsInput.shared_rules`` and refuses a run whose echo
(``ReviewGroupOutcome.rules_restored``) says they were dropped. The two services deploy
separately, so for the length of a deploy the orchestrator must still honour that sender —
this file holds the half that stays.
"""
from __future__ import annotations

from ai_council_shared.agent_job_contract import ReviewGroupInput
from ai_council_shared.workflows.review_groups import ReviewGroupsInput, restore_shared_rules


def test_the_bodies_go_back_on_every_group_and_the_count_comes_back() -> None:
    inp = ReviewGroupsInput(
        groups=[ReviewGroupInput(anchor="a", rules=["own"]), ReviewGroupInput(anchor="b")],
        shared_rules=["shared one", "shared two", "shared one"],
    )

    assert restore_shared_rules(inp) == 2  # noqa: PLR2004
    assert inp.groups[0].rules == ["shared one", "shared two", "own"]
    assert inp.groups[1].rules == ["shared one", "shared two"]


def test_a_current_dispatch_restores_nothing() -> None:
    inp = ReviewGroupsInput(groups=[ReviewGroupInput(anchor="a", rule_refs=["x.md"])])

    assert restore_shared_rules(inp) == 0
    assert inp.groups[0].rules == []
