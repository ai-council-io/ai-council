"""Tests for the Mode 5 server-side callbacks (decider + plan reviewer)."""

from __future__ import annotations

import pytest
from council_agent.control_protocol_callbacks import (
    build_permission_decider,
    build_plan_reviewer,
)
from council_agent.mentor_supervisor import PlanVerdict


@pytest.mark.asyncio
async def test_decider_allows_under_static_policy() -> None:
    # The decider is the static minimal policy ONLY — the live mentor steers via a
    # worker message (run_prompt), not through this per-action gate.
    decider = build_permission_decider()
    allow, reason = await decider("Write", {"file_path": "/x", "content": "y"})
    assert allow is True
    assert reason == ""


@pytest.mark.asyncio
async def test_decider_denies_when_static_policy_denies() -> None:
    # `git push` is pinned deny by the static policy (reserved for the commit-station).
    decider = build_permission_decider()
    allow, reason = await decider("Bash", {"command": "git push origin main"})
    assert allow is False
    assert reason


@pytest.mark.asyncio
async def test_decider_allows_arbitrary_bash_minimal_policy() -> None:
    # Minimal-restrictions: docker/multipass/sudo etc. run (the VM is the boundary).
    decider = build_permission_decider()
    for cmd in ("docker ps", "multipass list", "sudo apt update", "kill -9 1"):
        allow, _ = await decider("Bash", {"command": cmd})
        assert allow is True, cmd


@pytest.mark.asyncio
async def test_plan_reviewer_no_mentor_escalates() -> None:
    # No live mentor → every plan goes to the human (the plain card).
    reviewer = build_plan_reviewer(None)
    triage = await reviewer("do X")
    assert triage["action"] == "escalate"
    assert triage["deadlock"] is False


@pytest.mark.asyncio
async def test_plan_reviewer_approve() -> None:
    async def triage(_plan: str) -> PlanVerdict:
        return PlanVerdict("approve", "")

    reviewer = build_plan_reviewer(triage)
    result = await reviewer("add feature")
    assert result["action"] == "approve"


@pytest.mark.asyncio
async def test_plan_reviewer_reject_carries_correction() -> None:
    async def triage(_plan: str) -> PlanVerdict:
        return PlanVerdict("reject", "no tests planned")

    reviewer = build_plan_reviewer(triage)
    result = await reviewer("add feature")
    assert result["action"] == "reject"
    assert "no tests planned" in result["reason"]


@pytest.mark.asyncio
async def test_plan_reviewer_escalate_carries_decision() -> None:
    async def triage(_plan: str) -> PlanVerdict:
        return PlanVerdict("escalate", "which DB to use is a product call")

    reviewer = build_plan_reviewer(triage)
    result = await reviewer("add feature")
    assert result["action"] == "escalate"
    assert result["deadlock"] is False
    assert "product call" in result["reason"]


@pytest.mark.asyncio
async def test_plan_reviewer_round_cap_escalates_deadlock() -> None:
    # Three consecutive rejects → the 3rd stops auto-rejecting and escalates the
    # DEADLOCK to the human; afterwards the human owns it (every plan escalates).
    async def always_reject(_plan: str) -> PlanVerdict:
        return PlanVerdict("reject", "still wrong")

    reviewer = build_plan_reviewer(always_reject)
    assert (await reviewer("p"))["action"] == "reject"  # round 1
    assert (await reviewer("p"))["action"] == "reject"  # round 2
    third = await reviewer("p")  # round 3 → deadlock
    assert third["action"] == "escalate"
    assert third["deadlock"] is True
    # Human-gated now: even a fresh reject verdict still escalates.
    fourth = await reviewer("p")
    assert fourth["action"] == "escalate"
    assert fourth["deadlock"] is True
