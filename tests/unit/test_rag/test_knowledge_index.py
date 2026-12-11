"""Tests for KnowledgeIndexer (text format, payload, single + bulk delete)."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsResponse,
    UpsertResponse,
)
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from rag_service.knowledge_index import KnowledgeIndexer


@pytest.fixture
def fake_channel() -> AsyncMock:
    channel = AsyncMock()
    channel.close = lambda: None
    return channel


@pytest.fixture
def vector_stub() -> AsyncMock:
    stub = AsyncMock()
    stub.upsert = AsyncMock(return_value=UpsertResponse())
    stub.delete_points = AsyncMock(return_value=DeletePointsResponse(deleted_count=2))
    return stub


@pytest.mark.asyncio
async def test_index_builds_canonical_text_and_uses_shared_point_id(
    fake_channel: AsyncMock, vector_stub: AsyncMock,
) -> None:
    indexer = KnowledgeIndexer(channel_factory=lambda _: fake_channel)
    with patch(
        "rag_service.knowledge_index.VectorServiceStub", return_value=vector_stub,
    ):
        point_id = await indexer.index(
            project_id="proj-1",
            fqn="proj-1::knowledge/decision/adr-001",
            title="Use Postgres",
            content="We picked Postgres because …",
            entry_type="decision",
        )

    assert point_id == knowledge_point_id("proj-1::knowledge/decision/adr-001")

    vector_stub.upsert.assert_awaited_once()
    call = vector_stub.upsert.await_args
    req = call.args[0]
    assert req.collection_name == KNOWLEDGE_COLLECTION
    assert len(req.points) == 1
    point = req.points[0]
    assert point.id == point_id
    assert point.fqn.value == "proj-1::knowledge/decision/adr-001"
    # The embedded text LEADS with the title (AF-143). It used to lead with
    # `KnowledgeEntry: <fqn>`, which on a real FQN is 111 of the 160 characters the embedder
    # is given — 49 characters of title survived and the body never arrived at all. The
    # locators are still on the point, in `fqn` and in the metadata, where they cost nothing.
    assert point.text.startswith("Use Postgres")
    assert "type: decision" in point.text
    assert "KnowledgeEntry" not in point.text
    assert point.fqn.value not in point.text
    # The metadata still carries everything a reader needs to name the row.
    assert point.metadata["title"] == "Use Postgres"
    assert point.metadata["fqn"] == "proj-1::knowledge/decision/adr-001"
    # Decisions are tagged "adr" so RAG retrieval can score them higher;
    # the rest of the metadata is denormalised for filterability.
    metadata = dict(point.metadata)
    assert metadata["chunk_type"] == "adr"
    assert metadata["project_id"] == "proj-1"
    assert metadata["title"] == "Use Postgres"
    assert metadata["type"] == "decision"


@pytest.mark.asyncio
async def test_a_revision_gets_a_point_of_its_own_and_names_its_entry(
    fake_channel: AsyncMock, vector_stub: AsyncMock,
) -> None:
    """ADR-233 BR-4.5: a revision written on another line is not the entry's text — its point is its own (the id from
    the revision's address, so the head's point keeps the text every other line reads), and the entry's fqn rides on
    it beside the address, so a reader names the row by its entry and asks graph-service which text it gets."""
    from ai_council_shared.knowledge_visibility import REVISION_FIELD

    entry, revision = "p::knowledge/note/x", "p::knowledge/note/x@2"
    indexer = KnowledgeIndexer(channel_factory=lambda _: fake_channel)
    with patch("rag_service.knowledge_index.VectorServiceStub", return_value=vector_stub):
        point_id = await indexer.index(
            project_id="p", fqn=entry, title="T", content="the branch's text", entry_type="note", revision=revision,
        )
        head_id = await indexer.index(project_id="p", fqn=entry, title="T", content="the head", entry_type="note")

    revision_point, head_point = (call.args[0].points[0] for call in vector_stub.upsert.await_args_list)
    assert point_id == revision_point.id == knowledge_point_id(revision)
    assert head_id == head_point.id == knowledge_point_id(entry)
    assert point_id != head_id
    assert revision_point.fqn.value == entry
    assert dict(revision_point.metadata)[REVISION_FIELD] == revision
    assert REVISION_FIELD not in dict(head_point.metadata), "the head's point names no revision"


@pytest.mark.asyncio
async def test_index_unknown_entry_type_falls_back_to_insight(
    fake_channel: AsyncMock, vector_stub: AsyncMock,
) -> None:
    indexer = KnowledgeIndexer(channel_factory=lambda _: fake_channel)
    with patch(
        "rag_service.knowledge_index.VectorServiceStub", return_value=vector_stub,
    ):
        await indexer.index(
            project_id="p",
            fqn="p::knowledge/note/x",
            title="T",
            content="C",
            entry_type="unknown-type",
        )
    point = vector_stub.upsert.await_args.args[0].points[0]
    assert dict(point.metadata)["chunk_type"] == "insight"


@pytest.mark.asyncio
async def test_remove_with_empty_list_skips_grpc(
    fake_channel: AsyncMock, vector_stub: AsyncMock,
) -> None:
    indexer = KnowledgeIndexer(channel_factory=lambda _: fake_channel)
    with patch(
        "rag_service.knowledge_index.VectorServiceStub", return_value=vector_stub,
    ):
        deleted = await indexer.remove(project_id="p", fqns=[])
    assert deleted == 0
    vector_stub.delete_points.assert_not_called()


@pytest.mark.asyncio
async def test_remove_translates_fqns_to_shared_point_ids(
    fake_channel: AsyncMock, vector_stub: AsyncMock,
) -> None:
    indexer = KnowledgeIndexer(channel_factory=lambda _: fake_channel)
    fqns = ["p::knowledge/note/a", "p::knowledge/note/b"]
    with patch(
        "rag_service.knowledge_index.VectorServiceStub", return_value=vector_stub,
    ):
        deleted = await indexer.remove(project_id="p", fqns=fqns)

    assert deleted == 2
    req = vector_stub.delete_points.await_args.args[0]
    assert req.collection_name == KNOWLEDGE_COLLECTION
    assert list(req.point_ids) == [knowledge_point_id(f) for f in fqns]
