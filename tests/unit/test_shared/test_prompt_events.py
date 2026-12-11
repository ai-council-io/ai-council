"""Tests for the shared PromptEvent → chat-envelope projection.

Single source of truth used by BOTH the agent-gateway (authoritative
chat-history persistence) and the api-gateway (live WS display), so the
state-service parser can never drift from one producer.
"""
from __future__ import annotations

import dataclasses

from ai_council_proto.ai_council.agent.v1 import (
    CancelTurnRequest,
    CloneRepoRequest,
    ErrorEvent,
    MentorMessageEvent,
    ModelTokens,
    PromptEvent,
    RpcRequest,
    RunPromptRequest,
    TextDeltaEvent,
    TokenUsage,
    ToolResultEvent,
    ToolStartEvent,
    TurnCompleteEvent,
)
from ai_council_shared.prompt_events import (
    TOKEN_KINDS,
    current_oneof,
    is_armed_worker_run_prompt,
    prompt_event_payload,
)


def test_current_oneof_returns_active_branch() -> None:
    ev = PromptEvent(request_id="x", text_delta=TextDeltaEvent(text="hi"))
    assert current_oneof(ev, "payload") == "text_delta"


def test_current_oneof_none_when_unset() -> None:
    assert current_oneof(PromptEvent(request_id="x"), "payload") is None


def test_payload_text_delta() -> None:
    ev = PromptEvent(text_delta=TextDeltaEvent(text="hi"))
    assert prompt_event_payload(ev, "text_delta") == {"text": "hi"}


def test_payload_tool_start() -> None:
    ev = PromptEvent(
        tool_start=ToolStartEvent(tool_use_id="t1", tool="Read", input_json="{}"),
    )
    assert prompt_event_payload(ev, "tool_start") == {
        "tool_use_id": "t1", "tool": "Read", "input_json": "{}",
    }


def test_payload_tool_result() -> None:
    ev = PromptEvent(
        tool_result=ToolResultEvent(tool_use_id="t1", content="ok", is_error=False),
    )
    assert prompt_event_payload(ev, "tool_result") == {
        "tool_use_id": "t1", "content": "ok", "is_error": False,
    }


def test_payload_turn_complete_and_error_carry_their_tokens() -> None:
    # The persisted rows carry what the turn spent, by model and kind, so the budget sums them and the
    # history shows them after a reload. No price (owner decision 2026-10-28).
    usage = TokenUsage(reported=True, models=[ModelTokens(model="claude-sonnet-5-5", input_tokens=3,
                                                          output_tokens=9, cache_read_tokens=100,
                                                          cache_creation_one_hour_tokens=20)])
    ev = PromptEvent(turn_complete=TurnCompleteEvent(session_id="s", duration_ms=10, usage=usage))
    row = prompt_event_payload(ev, "turn_complete")
    assert row["session_id"] == "s" and row["duration_ms"] == 10 and "cost_usd" not in row
    assert row["tokens"]["reported"] is True
    (model,) = row["tokens"]["models"]
    assert set(model) == {"model", *TOKEN_KINDS}, "every kind the proto counts reaches the row"
    assert (model["model"], model["output_tokens"], model["cache_creation_one_hour_tokens"]) == (
        "claude-sonnet-5-5", 9, 20)
    err = prompt_event_payload(PromptEvent(error=ErrorEvent(message="boom", code="claude_error", usage=usage)),
                               "error")
    assert err["tokens"] == row["tokens"]
    unknown = prompt_event_payload(PromptEvent(turn_complete=TurnCompleteEvent(session_id="s")), "turn_complete")
    assert unknown["tokens"] == {"reported": False, "models": []}, "unknown, not zeros"


def test_the_row_names_every_kind_the_proto_counts() -> None:
    """The kinds are read off the proto, not restated: a new kind in ``ModelTokens`` that the row drops
    fails here."""
    proto_kinds = {f.name for f in dataclasses.fields(ModelTokens) if f.name != "model"}
    assert set(TOKEN_KINDS) == proto_kinds


def test_payload_mentor_message() -> None:
    ev = PromptEvent(
        mentor_message=MentorMessageEvent(
            request_id="r", variant="note", content="use the shared helper",
        ),
    )
    assert current_oneof(ev, "payload") == "mentor_message"
    assert prompt_event_payload(ev, "mentor_message") == {
        "variant": "note", "content": "use the shared helper",
    }


class TestIsArmedWorkerRunPrompt:
    """The predicate that decides whether a dispatch is a budget-less turn.

    Both the agent-gateway dispatch handler and the orchestrator dispatch
    activity must agree on this condition — one shared source of truth.
    """

    def test_worker_run_prompt_is_armed(self) -> None:
        req = RpcRequest(
            request_id="r1",
            run_prompt=RunPromptRequest(task_id="t1", message="hello"),
        )
        assert is_armed_worker_run_prompt(req) is True

    def test_run_prompt_with_system_prompt_override_is_not_armed(self) -> None:
        # Mentor/analysis sessions carry a system prompt override: they are
        # short-lived ops with an absolute deadline, not workspace turns.
        req = RpcRequest(
            request_id="r1",
            run_prompt=RunPromptRequest(
                task_id="t1", message="analyze", system_prompt_override="You are…",
            ),
        )
        assert is_armed_worker_run_prompt(req) is False

    def test_cancel_turn_is_not_armed(self) -> None:
        req = RpcRequest(
            request_id="r1", cancel_turn=CancelTurnRequest(prompt_request_id="r0"),
        )
        assert is_armed_worker_run_prompt(req) is False

    def test_clone_repo_is_not_armed(self) -> None:
        req = RpcRequest(
            request_id="r1", clone_repo=CloneRepoRequest(task_id="t1"),
        )
        assert is_armed_worker_run_prompt(req) is False

    def test_empty_payload_is_not_armed(self) -> None:
        assert is_armed_worker_run_prompt(RpcRequest(request_id="r1")) is False

    def test_non_message_object_is_not_armed(self) -> None:
        assert is_armed_worker_run_prompt(object()) is False
