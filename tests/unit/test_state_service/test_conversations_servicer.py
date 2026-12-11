"""Unit tests for the AI Chat conversation RPCs (migration 025).

Mirrors ``test_chat_messages_servicer.py``: the repository is mocked, so these
cover the servicer layer — converters, validation gates, limit clamping, the
fork snapshot rule, and request → repo forwarding.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    AppendConversationMessageRequest,
    AppendConversationMessagesRequest,
    CreateConversationRequest,
    DeleteConversationRequest,
    ForkConversationRequest,
    GetConversationByPublicTokenRequest,
    GetConversationRequest,
    ListConversationMessagesRequest,
    ListConversationsRequest,
    UpdateConversationRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ConversationMessage as ProtoConversationMessage,
)
from state_service.conversation_message_storage import ConversationTranscriptPage
from state_service.conversation_rpcs import _conversation_message_to_proto, _conversation_to_proto
from state_service.conversation_storage import ConversationTurnInFlightError
from state_service.models import Conversation, ConversationMessage
from state_service.servicer import StateServiceImpl


def _conv(**overrides: object) -> Conversation:
    base: dict[str, object] = {
        "id": "conv-1",
        "user_id": "user-1",
        "project_id": "project-1",
        "title": "My chat",
        "is_snapshot": False,
        "public_token": None,
        "forked_from_conversation_id": None,
        "forked_from_user_id": None,
        "created_at": datetime(2026, 5, 31, 12, 0, tzinfo=UTC),
        "updated_at": datetime(2026, 5, 31, 12, 30, tzinfo=UTC),
    }
    base.update(overrides)
    row = Conversation()
    for k, v in base.items():
        setattr(row, k, v)
    return row


def _msg(**overrides: object) -> ConversationMessage:
    base: dict[str, object] = {
        "id": 7,
        "conversation_id": "conv-1",
        "user_id": "user-1",
        "project_id": "project-1",
        "prompt_request_id": "prompt-1",
        "role": "assistant",
        "kind": "assistant_text",
        "content": "hello",
        "payload": {"model": "sonnet"},
        "attachments": None,
        "seq": 3,
        "turn_seq": 2,
        "created_at": datetime(2026, 5, 31, 12, 0, tzinfo=UTC),
    }
    base.update(overrides)
    row = ConversationMessage()
    for k, v in base.items():
        setattr(row, k, v)
    return row


def _impl(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo)


class TestConverters:
    def test_conversation_to_proto(self) -> None:
        proto = _conversation_to_proto(
            _conv(
                is_snapshot=True,
                public_token="tok-abc",
                forked_from_conversation_id="src-1",
                forked_from_user_id="sharer-1",
            ),
        )
        assert proto.id == "conv-1"
        assert proto.is_snapshot is True
        assert proto.public_token == "tok-abc"
        assert proto.forked_from_conversation_id == "src-1"
        assert proto.forked_from_user_id == "sharer-1"
        assert proto.created_at.seconds > 0
        assert proto.updated_at.seconds > 0

    def test_conversation_null_optionals_become_empty(self) -> None:
        proto = _conversation_to_proto(_conv())
        assert proto.public_token == ""
        assert proto.forked_from_conversation_id == ""
        assert proto.forked_from_user_id == ""

    def test_conversation_message_to_proto(self) -> None:
        proto = _conversation_message_to_proto(_msg())
        assert proto.id == 7
        assert proto.conversation_id == "conv-1"
        assert proto.kind == "assistant_text"
        assert proto.content == "hello"
        assert proto.payload_json == '{"model": "sonnet"}'
        assert proto.attachments_json == ""  # None → ""
        assert proto.seq == 3
        assert proto.turn_seq == 2


@pytest.mark.asyncio
class TestCreateConversation:
    async def test_requires_user_and_project(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.create_conversation(
                CreateConversationRequest(project_id="p"),
            )
        with pytest.raises(grpclib.GRPCError):
            await impl.create_conversation(
                CreateConversationRequest(user_id="u"),
            )

    async def test_happy_path_truncates_title(self) -> None:
        repo = MagicMock()
        repo.create_conversation = AsyncMock(return_value=_conv())
        impl = _impl(repo)
        await impl.create_conversation(
            CreateConversationRequest(
                user_id="u", project_id="p", title="x" * 500,
            ),
        )
        kwargs = repo.create_conversation.call_args.kwargs
        assert len(kwargs["title"]) == 200


@pytest.mark.asyncio
class TestGetConversation:
    async def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_conversation = AsyncMock(return_value=None)
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.get_conversation(
                GetConversationRequest(conversation_id="c", user_id="u"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_empty_user_id_bypasses_scope(self) -> None:
        # The public-token read path passes user_id="" — the repo gets None
        # (no ownership filter) rather than the empty string.
        repo = MagicMock()
        repo.get_conversation = AsyncMock(return_value=_conv())
        impl = _impl(repo)
        await impl.get_conversation(
            GetConversationRequest(conversation_id="c", user_id=""),
        )
        assert repo.get_conversation.call_args.kwargs["user_id"] is None


@pytest.mark.asyncio
class TestListConversations:
    async def test_default_and_clamped_limit(self) -> None:
        repo = MagicMock()
        repo.list_conversations = AsyncMock(return_value=[])
        impl = _impl(repo)

        await impl.list_conversations(
            ListConversationsRequest(user_id="u", project_id="p"),
        )
        assert repo.list_conversations.call_args.kwargs["limit"] == 200

        await impl.list_conversations(
            ListConversationsRequest(user_id="u", project_id="p", limit=99999),
        )
        assert repo.list_conversations.call_args.kwargs["limit"] == 500


@pytest.mark.asyncio
class TestUpdateDelete:
    async def test_rename_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.update_conversation = AsyncMock(return_value=None)
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.update_conversation(
                UpdateConversationRequest(
                    conversation_id="c", user_id="u", title="New",
                ),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_rename_requires_title(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.update_conversation(
                UpdateConversationRequest(
                    conversation_id="c", user_id="u", title="   ",
                ),
            )

    async def test_delete_forwards_flag(self) -> None:
        repo = MagicMock()
        repo.delete_conversation = AsyncMock(return_value=True)
        impl = _impl(repo)
        resp = await impl.delete_conversation(
            DeleteConversationRequest(conversation_id="c", user_id="u"),
        )
        assert resp.deleted is True


@pytest.mark.asyncio
class TestAppendMessages:
    async def test_append_one_required_fields(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.append_conversation_message(
                AppendConversationMessageRequest(
                    message=ProtoConversationMessage(
                        user_id="u", role="user", kind="user_message",
                    ),
                ),
            )

    async def test_append_one_none_yields_empty_response(self) -> None:
        # Best-effort no-op (unknown conversation / owner mismatch): the
        # servicer returns an empty ChatMessage, like append_chat_message.
        # The 404 is raised one layer up, at the api-gateway route.
        repo = MagicMock()
        repo.append_conversation_message = AsyncMock(return_value=None)
        impl = _impl(repo)
        resp = await impl.append_conversation_message(
            AppendConversationMessageRequest(
                message=ProtoConversationMessage(
                    conversation_id="c", user_id="u",
                    role="user", kind="user_message",
                ),
            ),
        )
        assert resp.message.id == 0  # default proto value

    async def test_batch_rejects_divergent_conversation(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.append_conversation_messages(
                AppendConversationMessagesRequest(
                    messages=[
                        ProtoConversationMessage(
                            conversation_id="c", user_id="u",
                            role="user", kind="user_message",
                        ),
                        ProtoConversationMessage(
                            conversation_id="OTHER", user_id="u",
                            role="assistant", kind="assistant_text",
                        ),
                    ],
                ),
            )

    async def test_batch_forwards_specs(self) -> None:
        repo = MagicMock()
        repo.append_conversation_messages = AsyncMock(return_value=[_msg()])
        impl = _impl(repo)
        await impl.append_conversation_messages(
            AppendConversationMessagesRequest(
                messages=[
                    ProtoConversationMessage(
                        conversation_id="c", user_id="u",
                        role="assistant", kind="assistant_text",
                        content="hi", turn_seq=1,
                    ),
                ],
            ),
        )
        kwargs = repo.append_conversation_messages.call_args.kwargs
        assert kwargs["conversation_id"] == "c"
        assert kwargs["user_id"] == "u"
        assert kwargs["messages"][0]["kind"] == "assistant_text"


def _empty_page() -> ConversationTranscriptPage:
    """What the repository answers for a conversation with nothing in it.

    The shape matters: the servicer reads four counters off it, and a fake
    returning a bare list would be a different component than the one in
    production.
    """
    return ConversationTranscriptPage(
        messages=[], has_more_before=False, oldest_seq=0, latest_seq=0,
        total_count=0,
    )


@pytest.mark.asyncio
class TestListConversationMessages:
    async def test_default_and_clamped_limit(self) -> None:
        repo = MagicMock()
        repo.list_conversation_messages = AsyncMock(return_value=_empty_page())
        impl = _impl(repo)
        await impl.list_conversation_messages(
            ListConversationMessagesRequest(conversation_id="c", user_id="u"),
        )
        assert repo.list_conversation_messages.call_args.kwargs["limit"] == 1000
        await impl.list_conversation_messages(
            ListConversationMessagesRequest(
                conversation_id="c", user_id="u", limit=99999,
            ),
        )
        assert repo.list_conversation_messages.call_args.kwargs["limit"] == 5000

    async def test_empty_user_id_bypasses_scope(self) -> None:
        repo = MagicMock()
        repo.list_conversation_messages = AsyncMock(return_value=_empty_page())
        impl = _impl(repo)
        await impl.list_conversation_messages(
            ListConversationMessagesRequest(conversation_id="c", user_id=""),
        )
        assert repo.list_conversation_messages.call_args.kwargs["user_id"] is None

    async def test_two_cursors_at_once_are_refused(self) -> None:
        """A caller that asked two questions cannot know which answer it got."""
        repo = MagicMock()
        repo.list_conversation_messages = AsyncMock(return_value=_empty_page())
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.list_conversation_messages(
                ListConversationMessagesRequest(
                    conversation_id="c", user_id="u", before_seq=50, since_seq=10,
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo.list_conversation_messages.assert_not_awaited()

    async def test_the_cursors_reach_the_repository(self) -> None:
        repo = MagicMock()
        repo.list_conversation_messages = AsyncMock(return_value=_empty_page())
        impl = _impl(repo)
        await impl.list_conversation_messages(
            ListConversationMessagesRequest(
                conversation_id="c", user_id="u", before_seq=50,
            ),
        )
        assert repo.list_conversation_messages.call_args.kwargs["before_seq"] == 50
        await impl.list_conversation_messages(
            ListConversationMessagesRequest(
                conversation_id="c", user_id="u", since_seq=7,
            ),
        )
        assert repo.list_conversation_messages.call_args.kwargs["since_seq"] == 7


@pytest.mark.asyncio
class TestForkConversation:
    async def test_snapshot_requires_public_token(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.fork_conversation(
                ForkConversationRequest(
                    source_conversation_id="src",
                    target_user_id="u",
                    as_snapshot=True,  # no public_token → invalid
                ),
            )

    async def test_source_missing_raises_not_found(self) -> None:
        repo = MagicMock()
        repo.fork_conversation = AsyncMock(return_value=None)
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.fork_conversation(
                ForkConversationRequest(
                    source_conversation_id="src", target_user_id="u",
                ),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_email_share_forwards_provenance(self) -> None:
        repo = MagicMock()
        repo.fork_conversation = AsyncMock(return_value=_conv(id="new"))
        impl = _impl(repo)
        await impl.fork_conversation(
            ForkConversationRequest(
                source_conversation_id="src",
                target_user_id="recipient",
                actor_user_id="sharer",
                as_snapshot=False,
            ),
        )
        kwargs = repo.fork_conversation.call_args.kwargs
        assert kwargs["target_user_id"] == "recipient"
        assert kwargs["actor_user_id"] == "sharer"
        assert kwargs["as_snapshot"] is False

    async def test_pending_turn_maps_to_failed_precondition(self) -> None:
        # If the repository detects an in-flight assistant turn (last
        # persisted row is not turn_complete/error), it raises a domain
        # exception. The servicer must translate that to FAILED_PRECONDITION
        # so the api-gateway can map it to HTTP 409 and the UI surfaces a
        # "wait for the response to finish" message instead of corrupting
        # the snapshot.
        repo = MagicMock()
        repo.fork_conversation = AsyncMock(
            side_effect=ConversationTurnInFlightError(
                "source conversation has an in-flight assistant turn",
            ),
        )
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.fork_conversation(
                ForkConversationRequest(
                    source_conversation_id="src",
                    target_user_id="u",
                    actor_user_id="u",
                    as_snapshot=True,
                    public_token="tok",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        # The message is the API contract — api-gateway forwards it as the
        # 409 detail and the UI shows it verbatim, so changing its wording
        # is a UX-affecting change that should fail this test.
        assert "Wait for the AI response to finish" in (exc.value.message or "")


@pytest.mark.asyncio
class TestPublicToken:
    async def test_not_found_raises(self) -> None:
        repo = MagicMock()
        repo.get_conversation_by_public_token = AsyncMock(return_value=None)
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.get_conversation_by_public_token(
                GetConversationByPublicTokenRequest(public_token="nope"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_happy_path(self) -> None:
        repo = MagicMock()
        repo.get_conversation_by_public_token = AsyncMock(
            return_value=_conv(is_snapshot=True, public_token="tok"),
        )
        impl = _impl(repo)
        resp = await impl.get_conversation_by_public_token(
            GetConversationByPublicTokenRequest(public_token="tok"),
        )
        assert resp.conversation.public_token == "tok"
