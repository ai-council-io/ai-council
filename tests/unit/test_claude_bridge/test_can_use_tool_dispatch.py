"""Tests for the Mode 5 can_use_tool dispatcher (question / plan / permission)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from claude_bridge.can_use_tool_dispatch import (
    _parse_answers,
    _parse_plan_decision,
    build_can_use_tool_handler,
)
from claude_bridge.question_router import QuestionRouter


def _make(
    *,
    decider: Any = None,
    plan_reviewer: Any = None,
    mode_calls: list[str] | None = None,
) -> tuple[Any, QuestionRouter, list[Any]]:
    router = QuestionRouter()
    emitted: list[Any] = []

    async def emit(ev: Any) -> None:
        emitted.append(ev)

    async def default_decider(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    async def set_mode(mode: str) -> None:
        if mode_calls is not None:
            mode_calls.append(mode)

    ids = iter(f"q{i}" for i in range(1, 100))
    handler = build_can_use_tool_handler(
        question_router=router,
        emit=emit,
        permission_decider=decider or default_decider,
        new_id=lambda: next(ids),
        plan_reviewer=plan_reviewer,
        set_mode=set_mode,
    )
    return handler, router, emitted


def _triage(action: str, reason: str = "", *, deadlock: bool = False) -> Any:
    async def reviewer(_plan: str) -> dict[str, Any]:
        return {"action": action, "reason": reason, "exec_mode": "", "deadlock": deadlock}

    return reviewer


async def _emitted_qid(emitted: list[Any]) -> str:
    for _ in range(50):
        if emitted:
            return emitted[-1]["question_id"]
        await asyncio.sleep(0.005)
    raise AssertionError("no question_raised emitted")


@pytest.mark.asyncio
async def test_askuserquestion_emits_and_returns_answers() -> None:
    handler, router, emitted = _make()
    inp = {"questions": [{"question": "Pick a color", "options": [{"label": "Red"}]}]}
    task = asyncio.create_task(handler("AskUserQuestion", inp))
    qid = await _emitted_qid(emitted)
    # The emitted event is a structured question payload.
    payload = json.loads(emitted[-1]["question"])
    assert payload["kind"] == "question"
    assert payload["questions"][0]["question"] == "Pick a color"
    # Human answers via the router.
    router.answer(question_id=qid, answer=json.dumps({"answers": {"Pick a color": "Red"}}))
    result = await asyncio.wait_for(task, timeout=2.0)
    assert result["behavior"] == "allow"
    assert result["updatedInput"]["answers"] == {"Pick a color": "Red"}


@pytest.mark.asyncio
async def test_exitplanmode_auto_approved_allows_and_leaves_plan_mode() -> None:
    # Mentor APPROVES → no human; allow (with updatedInput) + leave plan mode +
    # a display-only auto-approved notice.
    mode_calls: list[str] = []
    handler, _router, emitted = _make(
        plan_reviewer=_triage("approve", "aligned"), mode_calls=mode_calls,
    )
    result = await asyncio.wait_for(
        handler("ExitPlanMode", {"plan": "do X"}), timeout=2.0,
    )
    assert result["behavior"] == "allow"
    assert result["updatedInput"] == {"plan": "do X"}
    assert mode_calls == [""]  # "" ⇒ runner resolves to the free execution mode
    payload = json.loads(emitted[-1]["question"])
    assert payload["kind"] == "plan_auto_approved"


@pytest.mark.asyncio
async def test_exitplanmode_auto_rejected_denies_with_correction() -> None:
    # Mentor REJECTS → no human; deny + the mentor's correction (worker re-plans) +
    # a display-only auto-rejected notice.
    handler, _router, emitted = _make(plan_reviewer=_triage("reject", "add tests first"))
    result = await asyncio.wait_for(
        handler("ExitPlanMode", {"plan": "do X"}), timeout=2.0,
    )
    assert result["behavior"] == "deny"
    assert "add tests first" in result["message"]
    payload = json.loads(emitted[-1]["question"])
    assert payload["kind"] == "plan_auto_rejected"


@pytest.mark.asyncio
async def test_exitplanmode_escalate_then_human_approve() -> None:
    # Mentor ESCALATES → human plan card; human approves → allow + leave plan mode.
    mode_calls: list[str] = []
    handler, router, emitted = _make(
        plan_reviewer=_triage("escalate", "which DB?", deadlock=True),
        mode_calls=mode_calls,
    )
    task = asyncio.create_task(handler("ExitPlanMode", {"plan": "do X"}))
    qid = await _emitted_qid(emitted)
    payload = json.loads(emitted[-1]["question"])
    assert payload["kind"] == "plan"
    assert payload["deadlock"] is True
    assert "which DB?" in payload["mentor_note"]
    router.answer(question_id=qid, answer=json.dumps({"decision": "approve"}))
    result = await asyncio.wait_for(task, timeout=2.0)
    assert result["behavior"] == "allow"
    assert result["updatedInput"] == {"plan": "do X"}
    assert mode_calls == [""]


@pytest.mark.asyncio
async def test_exitplanmode_escalate_then_human_reject() -> None:
    handler, router, emitted = _make(plan_reviewer=_triage("escalate"))
    task = asyncio.create_task(handler("ExitPlanMode", {"plan": "do X"}))
    qid = await _emitted_qid(emitted)
    router.answer(
        question_id=qid,
        answer=json.dumps({"decision": "reject", "feedback": "add tests first"}),
    )
    result = await asyncio.wait_for(task, timeout=2.0)
    assert result["behavior"] == "deny"
    assert "add tests first" in result["message"]


@pytest.mark.asyncio
async def test_no_plan_reviewer_escalates_to_human() -> None:
    # No mentor triage at all → the plain human plan card (parity fallback).
    handler, router, emitted = _make()
    task = asyncio.create_task(handler("ExitPlanMode", {"plan": "do X"}))
    qid = await _emitted_qid(emitted)
    assert json.loads(emitted[-1]["question"])["kind"] == "plan"
    router.answer(question_id=qid, answer=json.dumps({"decision": "approve"}))
    result = await asyncio.wait_for(task, timeout=2.0)
    assert result["behavior"] == "allow"


@pytest.mark.asyncio
async def test_other_tool_uses_permission_decider() -> None:
    async def decider(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return (False, "git push is owned by the UI") if tool == "Bash" else (True, "")

    handler, _router, _emitted = _make(decider=decider)
    allow = await handler("Write", {"file_path": "/x"})
    # The allow MUST echo updatedInput (a bare allow is a CLI ZodError).
    assert allow == {"behavior": "allow", "updatedInput": {"file_path": "/x"}}
    deny = await handler("Bash", {"command": "git push"})
    assert deny["behavior"] == "deny"
    assert "git push" in deny["message"]


def test_parse_answers_forms() -> None:
    qs = [{"question": "Q1"}]
    assert _parse_answers(json.dumps({"answers": {"Q1": "A"}}), qs) == {"Q1": "A"}
    assert _parse_answers(json.dumps({"Q1": "A"}), qs) == {"Q1": "A"}  # bare object
    assert _parse_answers("plain text", qs) == {"Q1": "plain text"}  # non-JSON fallback
    assert _parse_answers("plain", []) == {"answer": "plain"}  # no questions


def test_parse_plan_decision_forms() -> None:
    assert _parse_plan_decision(json.dumps({"decision": "approve"})) == (True, "")
    assert _parse_plan_decision(json.dumps({"decision": "reject", "feedback": "no"})) == (False, "no")
    assert _parse_plan_decision("approve") == (True, "")
    assert _parse_plan_decision("needs work") == (False, "needs work")
