"""Tests for ``StateServiceImpl.record_prompt_events`` — the streaming
chat-history persistence handler that owns the aggregation rules.

Covers the contract that:
* text_delta / thinking_delta chunks accumulate; they do NOT produce a
  row on their own.
* A non-text envelope flushes the accumulated text as one
  ``assistant_text`` row, then persists itself as a separate row.
* turn_complete carries cost / model / duration in payload.
* permission_request, question_raised, error, warning each map to one
  row with the right role + kind + payload.
* session_started and rate_limit_status are no-ops (state-service holds
  no chat row for them).
* All persistence calls go through the repository with turn_seq=-1
  (server picks MAX+1).
* Persistence failures inside the stream are swallowed, never raised.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import PromptChatEventEnvelope
from state_service.servicer import StateServiceImpl


def _envelope(kind: str, **payload: object) -> PromptChatEventEnvelope:
    """Build a wire envelope for one PromptEvent branch."""
    return PromptChatEventEnvelope(
        task_id="task-1",
        user_id="user-1",
        prompt_request_id="prompt-1",
        event_kind=kind,
        payload_json=json.dumps(payload),
    )


async def _stream_envelopes(
    *envs: PromptChatEventEnvelope,
) -> AsyncIterator[PromptChatEventEnvelope]:
    for e in envs:
        yield e


def _impl(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo)


def _capture_repo() -> tuple[MagicMock, list[dict[str, object]]]:
    """Return a repo mock + list capturing every append_chat_message call."""
    captured: list[dict[str, object]] = []

    async def _capture(**kwargs: object) -> object:
        captured.append(kwargs)
        return MagicMock(id=len(captured))

    repo = MagicMock()
    repo.append_chat_message = AsyncMock(side_effect=_capture)
    return repo, captured


@pytest.mark.asyncio
class TestRecordPromptEvents:
    async def test_text_delta_accumulates_until_non_text(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        resp = await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("text_delta", text="hello "),
                _envelope("text_delta", text="world"),
                _envelope("turn_complete", session_id="s1", cost_usd=0.01,
                          duration_ms=100),
            ),
        )

        kinds = [c["kind"] for c in captured]
        # text → flush as one assistant_text → turn_complete row
        assert kinds == ["assistant_text", "turn_complete"]
        assert captured[0]["content"] == "hello world"
        assert captured[0]["role"] == "assistant"
        assert resp.rows_persisted == 2

    async def test_a_verdict_on_a_card_is_persisted(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)
        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("question_raised", question="sign in?", question_id="q1"),
                _envelope(
                    "question_outcome", question_id="q1", status="rejected",
                    message="That is the sign-in link, not the code.",
                ),
            ),
        )

        assert [c["kind"] for c in captured] == ["question_raised", "question_outcome"]
        verdict = captured[1]
        assert verdict["role"] == "assistant"
        assert verdict["content"] == "That is the sign-in link, not the code."
        payload = cast("dict[str, object]", verdict["payload"])
        assert payload["question_id"] == "q1"
        assert payload["status"] == "rejected"

    async def test_a_late_verdict_still_lands(self) -> None:
        """Unlike a post-terminal card, a post-terminal VERDICT must persist: it
        resolves an existing card rather than opening one, and dropping it
        leaves that card claiming "checking…" for good."""
        repo, captured = _capture_repo()
        impl = _impl(repo)
        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("turn_complete", session_id="s1"),
                _envelope(
                    "question_outcome", question_id="q1", status="accepted",
                    message="Signed in.",
                ),
            ),
        )

        assert [c["kind"] for c in captured] == ["turn_complete", "question_outcome"]

    async def test_post_terminal_question_raised_is_dropped(self) -> None:
        # A question_raised emitted AFTER turn_complete (control-protocol race /
        # agent restart mid-question) must NOT be persisted — a post-terminal
        # question row wedges the chat into perpetual 'awaiting'.
        repo, captured = _capture_repo()
        impl = _impl(repo)
        resp = await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("text_delta", text="done"),
                _envelope("turn_complete", session_id="s1"),
                _envelope("question_raised", question="late?", question_id="q1"),
                _envelope("permission_request", prompt="late?", request_id="r1"),
            ),
        )
        kinds = [c["kind"] for c in captured]
        assert kinds == ["assistant_text", "turn_complete"]  # both late events dropped
        assert "question_raised" not in kinds
        assert "permission_request" not in kinds
        assert resp.rows_persisted == 2

    async def test_question_raised_before_turn_complete_is_kept(self) -> None:
        # Control: a normal in-turn question (BEFORE terminal) is persisted.
        repo, captured = _capture_repo()
        impl = _impl(repo)
        resp = await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("question_raised", question="ok?", question_id="q1"),
                _envelope("turn_complete", session_id="s1"),
            ),
        )
        kinds = [c["kind"] for c in captured]
        assert kinds == ["question_raised", "turn_complete"]
        assert resp.rows_persisted == 2

    async def test_user_id_derived_from_task_when_envelope_omits_it(self) -> None:
        """Server-side producers (agent-gateway) send task_id only and leave
        user_id empty — state-service must derive the owner from the task row
        so the denormalised chat_messages.user_id stays correct."""
        repo, captured = _capture_repo()
        repo.get_task = AsyncMock(return_value=MagicMock(user_id="owner-9"))
        impl = _impl(repo)

        envelope = PromptChatEventEnvelope(
            task_id="task-1",
            user_id="",  # agent-gateway leaves this empty
            prompt_request_id="prompt-1",
            event_kind="tool_start",
            payload_json=json.dumps({"tool_use_id": "t1", "tool": "Read",
                                     "input_json": "{}"}),
        )
        resp = await impl.record_prompt_events(_stream_envelopes(envelope))

        repo.get_task.assert_awaited_once_with("task-1")
        assert resp.rows_persisted == 1
        assert captured[0]["user_id"] == "owner-9"

    async def test_missing_task_and_user_closes_stream(self) -> None:
        """No task_id at all → cannot scope; stream closes with zero rows."""
        repo, captured = _capture_repo()
        repo.get_task = AsyncMock(return_value=None)
        impl = _impl(repo)

        envelope = PromptChatEventEnvelope(
            task_id="", user_id="", prompt_request_id="p",
            event_kind="tool_start", payload_json="{}",
        )
        resp = await impl.record_prompt_events(_stream_envelopes(envelope))
        assert resp.rows_persisted == 0
        assert captured == []

    async def test_non_text_event_flushes_text_first(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("text_delta", text="calling"),
                _envelope("tool_start", tool_use_id="t1", tool="Read",
                          input_json='{"path": "/x"}'),
                _envelope("tool_result", tool_use_id="t1",
                          content="lines", is_error=False),
                _envelope("text_delta", text="after"),
                _envelope("turn_complete", session_id="s1", cost_usd=0.0,
                          duration_ms=10),
            ),
        )
        kinds = [c["kind"] for c in captured]
        assert kinds == [
            "assistant_text", "tool_start", "tool_result",
            "assistant_text", "turn_complete",
        ]

    async def test_all_repo_calls_request_auto_turn_seq(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("tool_start", tool_use_id="t1", tool="Bash",
                          input_json="{}"),
                _envelope("tool_result", tool_use_id="t1", content="ok",
                          is_error=False),
            ),
        )
        # turn_seq=-1 means "server picks MAX+1" — handler always
        # delegates ordering to the repository.
        assert all(c["turn_seq"] == -1 for c in captured)

    async def test_permission_and_question_persist_with_payload(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("permission_request", request_id="p1",
                          prompt="Allow run?", destructive=True),
                _envelope("question_raised", question_id="q1",
                          question="Pick one"),
            ),
        )
        assert captured[0]["kind"] == "permission_request"
        assert captured[0]["content"] == "Allow run?"
        payload0 = cast("dict[str, object]", captured[0]["payload"])
        assert payload0["request_id"] == "p1"
        assert payload0["destructive"] is True
        assert captured[1]["kind"] == "question_raised"
        assert captured[1]["content"] == "Pick one"
        payload1 = cast("dict[str, object]", captured[1]["payload"])
        assert payload1["question_id"] == "q1"

    async def test_session_started_and_rate_limit_are_noops(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("session_started", session_id="s1", model="m"),
                _envelope("rate_limit_status", status="warn"),
            ),
        )
        assert captured == []

    async def test_error_and_warning_become_system_rows(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("error", message="boom", code="rc1"),
                _envelope("warning", message="soon-gone", code="dep"),
            ),
        )
        assert captured[0]["kind"] == "error"
        assert captured[0]["role"] == "system"
        assert captured[0]["content"] == "boom"
        assert captured[1]["kind"] == "warning"

    async def test_mentor_message_becomes_mentor_row(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("mentor_message", variant="note", content="use the helper"),
                _envelope("mentor_message", variant="improved", content="armed"),
                _envelope("mentor_message", variant="review_ok", content="ok"),
            ),
        )
        assert [c["role"] for c in captured] == ["mentor", "mentor", "mentor"]
        assert [c["kind"] for c in captured] == [
            "mentor_note", "mentor_message", "mentor_review_ok",
        ]
        assert captured[0]["content"] == "use the helper"

    async def test_persistence_failure_swallowed(self) -> None:
        # Repo raises — handler should keep iterating and return cleanly.
        repo = MagicMock()
        repo.append_chat_message = AsyncMock(side_effect=RuntimeError("db down"))
        impl = _impl(repo)

        resp = await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("text_delta", text="x"),
                _envelope("turn_complete", session_id="s", cost_usd=0,
                          duration_ms=0),
            ),
        )
        # No raise — bookkeeping says zero rows persisted.
        assert resp.rows_persisted == 0

    async def test_eof_with_unflushed_text_flushes(self) -> None:
        repo, captured = _capture_repo()
        impl = _impl(repo)

        # Text deltas arrive but no terminal event before EOF —
        # handler must still flush the buffer.
        await impl.record_prompt_events(
            _stream_envelopes(
                _envelope("text_delta", text="part"),
                _envelope("text_delta", text="ial"),
            ),
        )
        kinds = [c["kind"] for c in captured]
        contents = [c["content"] for c in captured]
        assert kinds == ["assistant_text"]
        assert contents == ["partial"]
