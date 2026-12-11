"""Unit tests for the chat-history RPCs (migration 019).

Covers:

* ``_chat_message_to_proto`` shapes a row correctly (JSON encode of
  payload/attachments, NULL → "" for optional strings, timestamp
  encoding).
* ``StateServiceImpl.append_chat_message`` validation gates
  (task_id / user_id / project_id / role / kind required).
* ``StateServiceImpl.list_chat_messages`` clamps the limit, forwards the
  (task_id, user_id) scope and the two cursors to the repository, and
  REFUSES a request that sets both cursors at once.
* ``GetTurnChatRows`` / ``FindChatRowsByQuestion`` — the targeted reads that
  replaced searching a tail window.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    AppendChatMessageRequest,
    FindChatRowsByQuestionRequest,
    GetTurnChatRowsRequest,
    ListChatMessagesRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ChatMessage as ProtoChatMessage,
)
from state_service.chat_rpcs import _chat_message_to_proto
from state_service.chat_storage import ChatTranscriptPage
from state_service.models import ChatMessage
from state_service.servicer import StateServiceImpl


def _row(**overrides: object) -> ChatMessage:
    base: dict[str, object] = {
        "id": 42,
        "task_id": "task-1",
        "user_id": "user-1",
        "project_id": "project-1",
        "session_id": "sess-1",
        "prompt_request_id": "prompt-1",
        "role": "assistant",
        "kind": "assistant_text",
        "content": "hello",
        "payload": {"key": "value"},
        "attachments": ["/tmp/a.txt"],
        "seq": 7,
        "change_seq": 9,
        "turn_seq": 1,
        "created_at": datetime(2026, 5, 3, 12, 0, tzinfo=UTC),
    }
    base.update(overrides)
    row = ChatMessage()
    for k, v in base.items():
        setattr(row, k, v)
    return row


class TestChatMessageToProto:
    def test_full_row(self) -> None:
        proto = _chat_message_to_proto(_row())
        assert proto.id == 42
        assert proto.task_id == "task-1"
        assert proto.user_id == "user-1"
        assert proto.project_id == "project-1"
        assert proto.role == "assistant"
        assert proto.kind == "assistant_text"
        assert proto.content == "hello"
        assert proto.session_id == "sess-1"
        assert proto.prompt_request_id == "prompt-1"
        assert proto.seq == 7
        # The revision counter has to survive the mapper, or a delta poll
        # cursors on zero and re-reads the world every second.
        assert proto.change_seq == 9
        assert proto.turn_seq == 1
        # JSONB columns are JSON-encoded for the wire so the schema is
        # free to evolve without a proto change.
        assert proto.payload_json == '{"key": "value"}'
        assert proto.attachments_json == '["/tmp/a.txt"]'
        assert proto.created_at.seconds > 0

    def test_optional_fields_null_become_empty(self) -> None:
        proto = _chat_message_to_proto(
            _row(
                session_id=None,
                prompt_request_id=None,
                content=None,
                payload=None,
                attachments=None,
            ),
        )
        assert proto.session_id == ""
        assert proto.prompt_request_id == ""
        assert proto.content == ""
        assert proto.payload_json == ""
        assert proto.attachments_json == ""


def _page(
    messages: list[ChatMessage] | None = None,
    **overrides: object,
) -> ChatTranscriptPage:
    """A repository page double.

    Built through the real dataclass on purpose: the counters are part of the
    read's contract now, and a hand-rolled stub with a ``messages`` attribute
    would keep passing after the servicer stopped forwarding them.
    """
    fields: dict[str, object] = {
        "messages": messages or [],
        "has_more_before": False,
        "oldest_seq": 0,
        "latest_change_seq": 0,
        "total_count": len(messages or []),
    }
    fields.update(overrides)
    return ChatTranscriptPage(**fields)  # type: ignore[arg-type]


def _impl(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo)


@pytest.mark.asyncio
class TestAppendChatMessage:
    async def test_required_fields(self) -> None:
        repo = MagicMock()
        impl = _impl(repo)

        # Empty task_id
        with pytest.raises(grpclib.GRPCError):
            await impl.append_chat_message(
                AppendChatMessageRequest(
                    message=ProtoChatMessage(
                        user_id="u", role="user", kind="user_message",
                    ),
                ),
            )

        # Empty user_id
        with pytest.raises(grpclib.GRPCError):
            await impl.append_chat_message(
                AppendChatMessageRequest(
                    message=ProtoChatMessage(
                        task_id="t", role="user", kind="user_message",
                    ),
                ),
            )

        # Empty role
        with pytest.raises(grpclib.GRPCError):
            await impl.append_chat_message(
                AppendChatMessageRequest(
                    message=ProtoChatMessage(
                        task_id="t", user_id="u", kind="user_message",
                    ),
                ),
            )

    async def test_happy_path_persists_decoded_payload(self) -> None:
        repo = MagicMock()
        repo.append_chat_message = AsyncMock(return_value=_row())
        impl = _impl(repo)

        # Note: project_id on the wire is ignored — state-service
        # resolves it from the task row server-side.
        req = AppendChatMessageRequest(
            message=ProtoChatMessage(
                task_id="task-1",
                user_id="user-1",
                role="user",
                kind="user_message",
                content="hi",
                payload_json='{"foo": "bar"}',
                attachments_json='["/x.txt"]',
                prompt_request_id="prompt-1",
                turn_seq=0,
            ),
        )
        resp = await impl.append_chat_message(req)
        assert resp.message.id == 42
        repo.append_chat_message.assert_awaited_once()
        kwargs = repo.append_chat_message.call_args.kwargs
        assert kwargs["payload"] == {"foo": "bar"}
        assert kwargs["attachments"] == ["/x.txt"]
        # Repository call no longer carries project_id — server lookup.
        assert "project_id" not in kwargs

    async def test_repo_returning_none_yields_empty_response(self) -> None:
        # Foreign-task / missing-task case: repo returns None; servicer
        # responds with an empty ChatMessage (best-effort no-op).
        repo = MagicMock()
        repo.append_chat_message = AsyncMock(return_value=None)
        impl = _impl(repo)

        resp = await impl.append_chat_message(
            AppendChatMessageRequest(
                message=ProtoChatMessage(
                    task_id="task-x",
                    user_id="user-x",
                    role="user",
                    kind="user_message",
                ),
            ),
        )
        assert resp.message.id == 0  # default proto value

    async def test_attachments_must_be_list(self) -> None:
        repo = MagicMock()
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError):
            await impl.append_chat_message(
                AppendChatMessageRequest(
                    message=ProtoChatMessage(
                        task_id="t", user_id="u",
                        role="user", kind="user_message",
                        attachments_json='{"not": "a list"}',
                    ),
                ),
            )


@pytest.mark.asyncio
class TestListChatMessages:
    async def test_required_fields(self) -> None:
        repo = MagicMock()
        impl = _impl(repo)

        with pytest.raises(grpclib.GRPCError):
            await impl.list_chat_messages(
                ListChatMessagesRequest(user_id="u"),
            )

        with pytest.raises(grpclib.GRPCError):
            await impl.list_chat_messages(
                ListChatMessagesRequest(task_id="t"),
            )

    async def test_default_limit_500_when_unset(self) -> None:
        repo = MagicMock()
        repo.list_chat_messages = AsyncMock(return_value=_page())
        impl = _impl(repo)

        await impl.list_chat_messages(
            ListChatMessagesRequest(task_id="t", user_id="u"),
        )
        kwargs = repo.list_chat_messages.call_args.kwargs
        assert kwargs["limit"] == 500

    async def test_limit_clamped_to_2000(self) -> None:
        repo = MagicMock()
        repo.list_chat_messages = AsyncMock(return_value=_page())
        impl = _impl(repo)

        await impl.list_chat_messages(
            ListChatMessagesRequest(task_id="t", user_id="u", limit=99999),
        )
        kwargs = repo.list_chat_messages.call_args.kwargs
        assert kwargs["limit"] == 2000

    async def test_response_contains_decoded_rows(self) -> None:
        repo = MagicMock()
        repo.list_chat_messages = AsyncMock(
            return_value=_page([_row(), _row(id=43)], total_count=2),
        )
        impl = _impl(repo)

        resp = await impl.list_chat_messages(
            ListChatMessagesRequest(task_id="t", user_id="u", limit=10),
        )
        assert [m.id for m in resp.messages] == [42, 43]

    async def test_cursors_are_forwarded(self) -> None:
        """Each cursor reaches the repository — a dropped one reads as "tail"
        and would quietly answer a different question than the caller asked."""
        repo = MagicMock()
        repo.list_chat_messages = AsyncMock(return_value=_page())
        impl = _impl(repo)

        await impl.list_chat_messages(
            ListChatMessagesRequest(task_id="t", user_id="u", before_seq=120),
        )
        assert repo.list_chat_messages.call_args.kwargs["before_seq"] == 120

        await impl.list_chat_messages(
            ListChatMessagesRequest(task_id="t", user_id="u", since_change_seq=7),
        )
        assert repo.list_chat_messages.call_args.kwargs["since_change_seq"] == 7

    async def test_both_cursors_is_refused(self) -> None:
        """Not resolved by precedence — refused.

        "rows before seq N" and "rows changed since revision M" are different
        questions. Silently picking one would surface as missing history far
        from here, long after the caller stopped being able to tell why.
        """
        repo = MagicMock()
        repo.list_chat_messages = AsyncMock(return_value=_page())
        impl = _impl(repo)

        with pytest.raises(grpclib.GRPCError):
            await impl.list_chat_messages(
                ListChatMessagesRequest(
                    task_id="t", user_id="u", before_seq=5, since_change_seq=3,
                ),
            )
        repo.list_chat_messages.assert_not_awaited()

    async def test_counters_reach_the_wire(self) -> None:
        """An empty window still has to say what it is a window OF."""
        repo = MagicMock()
        repo.list_chat_messages = AsyncMock(
            return_value=_page(
                [], has_more_before=True, oldest_seq=0,
                latest_change_seq=99, total_count=684,
            ),
        )
        impl = _impl(repo)

        resp = await impl.list_chat_messages(
            ListChatMessagesRequest(task_id="t", user_id="u"),
        )
        assert resp.has_more_before is True
        assert resp.latest_change_seq == 99
        assert resp.total_count == 684


@pytest.mark.asyncio
class TestTargetedChatReads:
    """The reads that replaced searching a tail window for one row."""

    async def test_turn_rows_require_the_turn(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.get_turn_chat_rows(
                GetTurnChatRowsRequest(task_id="t", user_id="u"),
            )

    async def test_turn_rows_are_scoped_to_the_turn(self) -> None:
        repo = MagicMock()
        repo.get_turn_chat_rows = AsyncMock(return_value=[_row()])
        impl = _impl(repo)

        resp = await impl.get_turn_chat_rows(
            GetTurnChatRowsRequest(
                task_id="t", user_id="u", prompt_request_id="prid-9",
            ),
        )
        assert [m.id for m in resp.messages] == [42]
        assert repo.get_turn_chat_rows.call_args.kwargs == {
            "task_id": "t", "user_id": "u", "prompt_request_id": "prid-9",
        }

    async def test_question_rows_require_the_question(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.find_chat_rows_by_question(
                FindChatRowsByQuestionRequest(task_id="t", user_id="u"),
            )

    async def test_question_rows_are_scoped_to_the_question(self) -> None:
        repo = MagicMock()
        repo.find_chat_rows_by_question = AsyncMock(return_value=[_row()])
        impl = _impl(repo)

        resp = await impl.find_chat_rows_by_question(
            FindChatRowsByQuestionRequest(
                task_id="t", user_id="u", question_id="q-1",
            ),
        )
        assert [m.id for m in resp.messages] == [42]
        assert repo.find_chat_rows_by_question.call_args.kwargs == {
            "task_id": "t", "user_id": "u", "question_id": "q-1",
        }
