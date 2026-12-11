"""Server-side callbacks the claude-bridge Mode 5 dispatcher injects into the
``ClaudeCodeRunner`` (control-protocol path).

These keep the permission AUTHORITY in council-agent — the bridge only transports
the ``can_use_tool`` round trip:

* ``permission_decider(tool, input) -> (allow, reason)`` — the static MINIMAL
  policy (:func:`permission_policy.decide`): every tool is allowed except
  ``git commit`` / ``git push`` (reserved for the UI commit-station). The agent
  runs on a dedicated isolated VM, so the VM is the sandbox. The live mentor is
  NOT wired here: it watches the worker's output STREAM and steers by sending the
  worker a follow-up message (run-prompt handler), independent of this gate — the
  worker runs in ``bypassPermissions`` where ``can_use_tool`` does not fire for
  Write/Bash anyway, so a per-action mentor hook would be inert.
* ``plan_reviewer(plan) -> PlanTriage`` — the mentor's 3-way plan triage
  (auto-approve / auto-return-for-revision / escalate-to-human), with a per-task
  round cap that hands a deadlock to the human.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from council_agent.permission_policy import decide

if TYPE_CHECKING:
    from claude_bridge.can_use_tool_dispatch import PlanTriage

    from council_agent.mentor_supervisor import PlanVerdict

logger = logging.getLogger(__name__)

# Mentor 3-way plan triage (holder.triage_plan); None ⇒ no live mentor.
MentorTriage = Callable[[str], Awaitable["PlanVerdict | None"]]
PermissionDecider = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]]
PlanReviewer = Callable[[str], Awaitable["PlanTriage"]]

# Consecutive mentor rejections before we stop auto-rejecting and hand the
# deadlock to the human ("Chat about this").
_MAX_PLAN_ROUNDS = 3


def build_permission_decider() -> PermissionDecider:
    """Per-action gate = the static MINIMAL policy only (git commit/push reserved).

    The live mentor does NOT gate per action: it watches the worker's output stream
    and steers by sending the worker a follow-up message (run-prompt handler), which
    is mode-independent. A per-action mentor hook would be inert anyway — the worker
    executes in ``bypassPermissions`` where ``can_use_tool`` does not fire for
    Write/Bash. So this decider applies the static policy and nothing else.
    """

    async def permission_decider(
        tool_name: str, tool_input: dict[str, Any],
    ) -> tuple[bool, str]:
        decision = decide(tool_name=tool_name, tool_input=tool_input)
        return decision.decision == "allow", decision.reason or ""

    return permission_decider


def build_plan_reviewer(mentor_triage: MentorTriage | None) -> PlanReviewer:
    """Mentor-as-first-gate plan triage with a per-task round cap.

    The mentor classifies each plan: ``approve`` (auto-approve → execute),
    ``reject`` (auto-return with a correction → worker re-plans), or ``escalate``
    (a genuine product decision → human card). After ``_MAX_PLAN_ROUNDS``
    consecutive rejects we stop auto-rejecting and escalate the DEADLOCK to the
    human (UI offers "Chat about this"); from then on the human owns this plan and
    the mentor only advises. With no live mentor, every plan goes to the human
    (the plain card — parity with the pre-triage behaviour).
    """
    # Per-task state (this reviewer is built once per persistent task runner).
    state = {"rejects": 0, "human_gated": False}

    def _escalate(reason: str, *, deadlock: bool) -> PlanTriage:
        return {
            "action": "escalate", "reason": reason,
            "exec_mode": "", "deadlock": deadlock,
        }

    async def _verdict(plan: str) -> PlanVerdict | None:
        if mentor_triage is None:
            return None
        try:
            return await mentor_triage(plan)
        except Exception:
            logger.warning("plan triage raised — escalating to human", exc_info=True)
            return None

    async def plan_reviewer(plan: str) -> PlanTriage:
        verdict = await _verdict(plan)
        # Deadlocked earlier (or no mentor): the human decides; mentor advises only.
        if state["human_gated"] or verdict is None:
            return _escalate(verdict.reason if verdict else "", deadlock=state["human_gated"])
        if verdict.action == "approve":
            state["rejects"] = 0
            return {
                "action": "approve", "reason": verdict.reason,
                "exec_mode": "", "deadlock": False,
            }
        if verdict.action == "reject":
            state["rejects"] += 1
            if state["rejects"] >= _MAX_PLAN_ROUNDS:
                state["human_gated"] = True
                return _escalate(verdict.reason, deadlock=True)
            return {
                "action": "reject", "reason": verdict.reason,
                "exec_mode": "", "deadlock": False,
            }
        # mentor judged it a genuine product decision
        return _escalate(verdict.reason, deadlock=False)

    return plan_reviewer
