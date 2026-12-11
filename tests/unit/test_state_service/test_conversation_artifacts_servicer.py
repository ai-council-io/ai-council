"""Unit tests for the conversation-artifact RPCs (migration 032).

Mirrors ``test_conversations_servicer.py``: the repository is mocked, so these
cover the servicer layer — the converter (content included only on Get),
validation gates, NOT_FOUND mapping, and request → repo forwarding.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ConversationArtifact as ProtoConversationArtifact,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateConversationArtifactRequest,
    GetConversationArtifactRequest,
    ListConversationArtifactsRequest,
)
from state_service.conversation_rpcs import _conversation_artifact_to_proto
from state_service.models import ConversationArtifact
from state_service.servicer import StateServiceImpl


def _artifact(**overrides: object) -> ConversationArtifact:
    base: dict[str, object] = {
        "id": "art-1",
        "conversation_id": "conv-1",
        "user_id": "user-1",
        "project_id": "project-1",
        "company_id": "company-1",
        "message_seq": 4,
        "filename": "analysis.md",
        "mime_type": "text/markdown",
        "size_bytes": 5,
        "sha256": "abc123",
        "content": b"hello",
        "created_at": datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
    }
    base.update(overrides)
    row = ConversationArtifact()
    for k, v in base.items():
        setattr(row, k, v)
    return row


def _impl(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo)


class TestConverter:
    def test_metadata_only_omits_content(self) -> None:
        proto = _conversation_artifact_to_proto(_artifact(), include_content=False)
        assert proto.id == "art-1"
        assert proto.filename == "analysis.md"
        assert proto.size_bytes == 5
        assert proto.sha256 == "abc123"
        assert proto.message_seq == 4
        assert proto.content == b""  # NOT echoed
        assert proto.created_at.seconds > 0

    def test_include_content_populates_bytes(self) -> None:
        proto = _conversation_artifact_to_proto(_artifact(), include_content=True)
        assert proto.content == b"hello"

    def test_null_company_becomes_empty(self) -> None:
        proto = _conversation_artifact_to_proto(
            _artifact(company_id=None), include_content=False,
        )
        assert proto.company_id == ""


@pytest.mark.asyncio
class TestCreate:
    async def test_forwards_and_returns_metadata(self) -> None:
        repo = MagicMock()
        repo.create_conversation_artifact = AsyncMock(return_value=_artifact())
        impl = _impl(repo)
        resp = await impl.create_conversation_artifact(
            CreateConversationArtifactRequest(
                artifact=ProtoConversationArtifact(
                    conversation_id="conv-1", filename="analysis.md",
                    content=b"hello", mime_type="text/markdown", message_seq=4,
                ),
            ),
        )
        assert resp.artifact.id == "art-1"
        assert resp.artifact.content == b""  # never echoed
        repo.create_conversation_artifact.assert_awaited_once()
        kwargs = repo.create_conversation_artifact.await_args.kwargs
        assert kwargs["conversation_id"] == "conv-1"
        assert kwargs["filename"] == "analysis.md"
        assert kwargs["content"] == b"hello"

    async def test_missing_conversation_id_invalid(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.create_conversation_artifact(
                CreateConversationArtifactRequest(
                    artifact=ProtoConversationArtifact(
                        filename="a.md", content=b"x",
                    ),
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_content_invalid(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.create_conversation_artifact(
                CreateConversationArtifactRequest(
                    artifact=ProtoConversationArtifact(
                        conversation_id="conv-1", filename="a.md", content=b"",
                    ),
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_conversation_is_not_found(self) -> None:
        repo = MagicMock()
        repo.create_conversation_artifact = AsyncMock(return_value=None)
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.create_conversation_artifact(
                CreateConversationArtifactRequest(
                    artifact=ProtoConversationArtifact(
                        conversation_id="ghost", filename="a.md", content=b"x",
                    ),
                ),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestGet:
    async def test_returns_content(self) -> None:
        repo = MagicMock()
        repo.get_conversation_artifact = AsyncMock(return_value=_artifact())
        impl = _impl(repo)
        resp = await impl.get_conversation_artifact(
            GetConversationArtifactRequest(
                artifact_id="art-1", conversation_id="conv-1",
            ),
        )
        assert resp.artifact.content == b"hello"
        repo.get_conversation_artifact.assert_awaited_once_with(
            artifact_id="art-1", conversation_id="conv-1",
        )

    async def test_missing_is_not_found(self) -> None:
        repo = MagicMock()
        repo.get_conversation_artifact = AsyncMock(return_value=None)
        impl = _impl(repo)
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.get_conversation_artifact(
                GetConversationArtifactRequest(
                    artifact_id="ghost", conversation_id="conv-1",
                ),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_missing_ids_invalid(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.get_conversation_artifact(
                GetConversationArtifactRequest(artifact_id="", conversation_id=""),
            )


@pytest.mark.asyncio
class TestList:
    async def test_returns_metadata_only(self) -> None:
        repo = MagicMock()
        repo.list_conversation_artifacts = AsyncMock(
            return_value=[_artifact(), _artifact(id="art-2", filename="b.md")],
        )
        impl = _impl(repo)
        resp = await impl.list_conversation_artifacts(
            ListConversationArtifactsRequest(conversation_id="conv-1"),
        )
        assert [a.filename for a in resp.artifacts] == ["analysis.md", "b.md"]
        assert all(a.content == b"" for a in resp.artifacts)

    async def test_missing_conversation_id_invalid(self) -> None:
        impl = _impl(MagicMock())
        with pytest.raises(grpclib.GRPCError):
            await impl.list_conversation_artifacts(
                ListConversationArtifactsRequest(conversation_id=""),
            )
