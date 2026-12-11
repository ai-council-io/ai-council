"""``can_use_tool`` dispatcher for the Mode 5 control protocol.

Builds the ``on_can_use_tool(tool_name, tool_input) -> response`` callable that
:class:`ControlProtocolSession` invokes for every tool the worker calls. One of
three branches runs, all answered with no timeout (the control protocol waits
indefinitely):

* **AskUserQuestion** → emit a structured ``question_raised`` event to the UI,
  await the human's answer, return ``allow`` with
  ``updatedInput.answers = {question_text: chosen_label}`` (the proven way to
  return an answer to the model — see KB "...control-protocol-mode-5").
* **ExitPlanMode** → optional mentor pre-review (advisory note), emit a plan
  card to the UI, await the human's approve/reject, return ``allow`` (approved)
  or ``deny`` + feedback (revise).
* **any other tool** → defer to the injected server-side ``permission_decider``
  (static policy + mentor — same authority as the legacy PreToolUse hook).

The event surface reuses the existing ``question_raised`` channel: the
structured payload is JSON-encoded into its ``question`` string field with a
``kind`` discriminator (``"question"`` / ``"plan"``) so NO proto change is
needed. The human's answer (a string routed back via ``answer_question``) is
JSON: ``{"answers": {...}}`` for a question, or
``{"decision": "approve"|"reject", "feedback": "..."}`` for a plan. Plain
non-JSON strings are tolerated (single-question / approve fallback).
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict

from claude_bridge.protocol import QuestionRaisedResponse, ServerMessage
from claude_bridge.question_router import QuestionRouter


class PlanTriage(TypedDict):
    """The mentor's triage of a worker plan (council-agent computes it, applying
    the per-task round cap; the dispatcher only ACTS on it).

    * ``approve`` — auto-approve; the dispatcher sets ``exec_mode`` + allows.
    * ``reject`` — auto-return for revision; ``reason`` is the mentor's
      correction (the worker re-plans).
    * ``escalate`` — hand to the human (a plan card); ``deadlock`` is True when
      escalation is the 3-round cap (the UI offers "Chat about this").
    """

    action: Literal["approve", "reject", "escalate"]
    reason: str
    exec_mode: str
    deadlock: bool


# (allow, reason) — reason is surfaced to the model on deny.
PermissionDecider = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]]
# Mentor triage of a plan → a structured 3-way verdict (see PlanTriage).
PlanReviewer = Callable[[str], Awaitable[PlanTriage]]
# Switch the live session's permission mode (set_permission_mode on the persistent
# control-protocol session) — used to leave ``plan`` mode on approval so the worker
# can execute. ``None`` when the runner has no live session to switch.
SetMode = Callable[[str], Awaitable[None]]
# Push a ServerMessage (question_raised) into the run's output stream.
Emit = Callable[[ServerMessage], Awaitable[None]]
NewId = Callable[[], str]

OnCanUseTool = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def build_can_use_tool_handler(
    *,
    question_router: QuestionRouter,
    emit: Emit,
    permission_decider: PermissionDecider,
    new_id: NewId,
    plan_reviewer: PlanReviewer | None = None,
    set_mode: SetMode | None = None,
) -> OnCanUseTool:
    """Compose the ``on_can_use_tool`` callable from injected collaborators."""

    async def handler(tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "AskUserQuestion":
            return await _handle_question(
                tool_input, question_router=question_router, emit=emit, new_id=new_id,
            )
        if tool_name == "ExitPlanMode":
            return await _handle_plan(
                tool_input, question_router=question_router, emit=emit,
                new_id=new_id, plan_reviewer=plan_reviewer, set_mode=set_mode,
            )
        allow, reason = await permission_decider(tool_name, tool_input)
        if allow:
            # The CLI validates the allow response as a union that REQUIRES
            # ``updatedInput`` — a bare {"behavior":"allow"} is a ZodError
            # (invalid_union) and the tool fails. Echo the input unmodified.
            return {"behavior": "allow", "updatedInput": tool_input}
        return {"behavior": "deny", "message": reason or "Denied by project policy."}

    return handler


async def _handle_question(
    tool_input: dict[str, Any],
    *,
    question_router: QuestionRouter,
    emit: Emit,
    new_id: NewId,
) -> dict[str, Any]:
    qid = new_id()
    questions = tool_input.get("questions")
    questions = questions if isinstance(questions, list) else []
    await emit(QuestionRaisedResponse(
        type="question_raised",
        question_id=qid,
        question=json.dumps({"kind": "question", "questions": questions}),
    ))
    answer = await question_router.await_answer(question_id=qid, timeout=None)
    answers = _parse_answers(answer, questions)
    updated = dict(tool_input)
    updated["answers"] = answers
    return {"behavior": "allow", "updatedInput": updated}


async def _handle_plan(
    tool_input: dict[str, Any],
    *,
    question_router: QuestionRouter,
    emit: Emit,
    new_id: NewId,
    plan_reviewer: PlanReviewer | None,
    set_mode: SetMode | None,
) -> dict[str, Any]:
    """Act on the mentor's plan triage (auto-approve / auto-reject / escalate).

    The mentor is the FIRST gate: it auto-approves a sound plan (set exec mode +
    allow, so the worker executes — leaving ``plan`` mode is what makes execution
    work in the persistent session), auto-returns a convention/knowledge-conflicting
    plan for revision (deny + correction, worker re-plans), or escalates a genuine
    product decision to the human (a plan card). The per-task round cap + the
    deadlock→"Chat about this" handoff are decided by ``plan_reviewer`` upstream.
    """
    plan = str(tool_input.get("plan", ""))
    triage = await _run_plan_triage(plan, plan_reviewer)
    action = triage["action"]

    if action == "approve":
        await emit(QuestionRaisedResponse(
            type="question_raised", question_id=new_id(),
            question=json.dumps(
                {"kind": "plan_auto_approved", "plan": plan, "reason": triage["reason"]},
            ),
        ))
        # Leave plan mode so the worker executes (free / no per-action prompts —
        # the mentor reviews the result asynchronously via review-steer, and hard
        # limits stay enforced by the tool allow/deny list). ``""`` ⇒ the worker's
        # normal execution mode.
        await _switch_mode(set_mode, triage["exec_mode"])
        return {"behavior": "allow", "updatedInput": tool_input}

    if action == "reject":
        await emit(QuestionRaisedResponse(
            type="question_raised", question_id=new_id(),
            question=json.dumps(
                {"kind": "plan_auto_rejected", "plan": plan, "reason": triage["reason"]},
            ),
        ))
        return {
            "behavior": "deny",
            "message": triage["reason"]
            or "Plan conflicts with project conventions/knowledge — please revise.",
        }

    # escalate → human plan card. ``deadlock`` (the 3-round cap) tells the UI to
    # offer "Chat about this".
    qid = new_id()
    await emit(QuestionRaisedResponse(
        type="question_raised", question_id=qid,
        question=json.dumps({
            "kind": "plan", "plan": plan,
            "mentor_note": triage["reason"], "deadlock": triage["deadlock"],
        }),
    ))
    answer = await question_router.await_answer(question_id=qid, timeout=None)
    approve, feedback = _parse_plan_decision(answer)
    if approve:
        await _switch_mode(set_mode, "")  # leave plan mode → free execution
        return {"behavior": "allow", "updatedInput": tool_input}
    return {
        "behavior": "deny",
        "message": feedback or "Plan rejected — please revise and re-present it.",
    }


async def _run_plan_triage(
    plan: str, plan_reviewer: PlanReviewer | None,
) -> PlanTriage:
    """Get the triage verdict, defaulting to escalate-to-human (no mentor, or a
    triage failure — never silently auto-approve)."""
    fallback: PlanTriage = {
        "action": "escalate", "reason": "", "exec_mode": "", "deadlock": False,
    }
    if plan_reviewer is None:
        return fallback
    try:
        return await plan_reviewer(plan)
    except Exception:  # noqa: BLE001 — triage is best-effort; fall back to the human
        return fallback


async def _switch_mode(set_mode: SetMode | None, mode: str) -> None:
    if set_mode is not None:
        with contextlib.suppress(Exception):
            await set_mode(mode)


def _parse_answers(answer: str, questions: list[Any]) -> dict[str, Any]:
    """Build the ``answers`` map the CLI expects (question text → label[s]).

    Preferred wire form: ``{"answers": {q: label}}``. Tolerates a bare object
    (treated as the answers map) and a plain string (mapped to the single
    question's text, or "answer" if none).
    """
    try:
        parsed = json.loads(answer)
    except (json.JSONDecodeError, TypeError):
        key = _first_question_text(questions)
        return {key: answer}
    if isinstance(parsed, dict):
        inner = parsed.get("answers")
        if isinstance(inner, dict):
            return inner
        return parsed
    # JSON but not an object (e.g. a bare string/number) → single-question map.
    return {_first_question_text(questions): answer}


def _parse_plan_decision(answer: str) -> tuple[bool, str]:
    """Return (approve, feedback). Wire form: ``{"decision":"approve"|"reject",
    "feedback":"..."}``. Tolerates a plain string ("approve"/"reject", else
    treated as reject-with-feedback)."""
    try:
        parsed = json.loads(answer)
    except (json.JSONDecodeError, TypeError):
        text = answer.strip().lower()
        if text in {"approve", "approved", "yes", "ok"}:
            return True, ""
        return False, answer.strip()
    if isinstance(parsed, dict):
        decision = str(parsed.get("decision", "")).lower()
        feedback = str(parsed.get("feedback", ""))
        return decision in {"approve", "approved", "yes", "ok"}, feedback
    return False, ""


def _first_question_text(questions: list[Any]) -> str:
    if questions and isinstance(questions[0], dict):
        q = questions[0].get("question")
        if isinstance(q, str) and q:
            return q
    return "answer"
