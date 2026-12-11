"""Tests for VectorServiceImpl."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import (
    DeleteCollectionRequest,
    EmbeddingSide,
    EmbedRequest,
    SearchRequest,
    UpsertRequest,
    VectorPoint,
)
from ai_council_shared.embedding_model import model_for
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from vector_service.servicer import VectorServiceImpl


@pytest.fixture
def mock_repo() -> AsyncMock:
    repo = AsyncMock()
    repo.ensure_collection = AsyncMock()
    repo.upsert = AsyncMock(return_value=2)
    repo.search = AsyncMock(return_value=[
        {"id": "1", "fqn": "a", "text": "hello", "score": 0.95},
    ])
    repo.search_by_point_id = AsyncMock(return_value=[
        {"id": "self", "fqn": "self-fqn", "text": "self", "score": 1.0},
        {"id": "neighbour", "fqn": "neighbour-fqn", "text": "neighbour", "score": 0.91},
    ])
    repo.delete_collection = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def mock_embedder() -> MagicMock:
    embedder = MagicMock()
    embedder.embed_documents = MagicMock(return_value=[[0.1, 0.2], [0.3, 0.4]])
    embedder.embed_queries = MagicMock(return_value=[[0.1, 0.2], [0.3, 0.4]])
    # The servicer offloads embedding to the async wrappers (see Embedder) so
    # the gRPC event loop is never blocked by ONNX inference. There is no side-less
    # wrapper to stub: on an asymmetric model a query and a document are different
    # calls, and a fake that merged them could not fail the way production would.
    embedder.embed_documents_async = AsyncMock(return_value=[[0.1, 0.2], [0.3, 0.4]])
    embedder.embed_queries_async = AsyncMock(return_value=[[0.1, 0.2], [0.3, 0.4]])
    embedder.embed_query_async = AsyncMock(return_value=[0.1, 0.2])
    return embedder


@pytest.fixture
def servicer(mock_repo: AsyncMock, mock_embedder: MagicMock) -> VectorServiceImpl:
    return VectorServiceImpl(mock_repo, mock_embedder)


class TestEmbed:
    @pytest.mark.asyncio
    async def test_embed_returns_embeddings(self, servicer: VectorServiceImpl) -> None:
        resp = await servicer.embed(EmbedRequest(
            texts=["hello", "world"], side=EmbeddingSide.DOCUMENT,
        ))
        assert len(resp.embeddings) == 2
        assert resp.embeddings[0].values == [0.1, 0.2]

    @pytest.mark.asyncio
    async def test_the_declared_side_picks_the_door(
        self, servicer: VectorServiceImpl, mock_embedder: MagicMock,
    ) -> None:
        """QUERY and DOCUMENT are not two names for one call, so they must not share one."""
        await servicer.embed(EmbedRequest(texts=["q"], side=EmbeddingSide.QUERY))
        mock_embedder.embed_queries_async.assert_awaited_once_with(["q"], "", model_for(""))
        mock_embedder.embed_documents_async.assert_not_awaited()

        mock_embedder.embed_queries_async.reset_mock()
        await servicer.embed(EmbedRequest(texts=["d"], side=EmbeddingSide.DOCUMENT))
        mock_embedder.embed_documents_async.assert_awaited_once_with(["d"], "", model_for(""))
        mock_embedder.embed_queries_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_undeclared_side_is_refused_rather_than_guessed(
        self, servicer: VectorServiceImpl, mock_embedder: MagicMock,
    ) -> None:
        """The control case for the whole change (AF-196).

        Defaulting an unset side to DOCUMENT would be the friendly choice and would silently
        rebuild the exact defect: a caller embedding a question would get the symmetric
        treatment and never find out. Refusing costs one error message once.
        """
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.embed(EmbedRequest(texts=["hello"]))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        mock_embedder.embed_documents_async.assert_not_awaited()
        mock_embedder.embed_queries_async.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_embed_error_raises_grpc_internal(
        self, servicer: VectorServiceImpl, mock_embedder: MagicMock,
    ) -> None:
        mock_embedder.embed_documents_async.side_effect = RuntimeError("model crashed")
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.embed(EmbedRequest(texts=["fail"], side=EmbeddingSide.DOCUMENT))
        assert exc_info.value.status == grpclib.const.Status.INTERNAL


class TestUpsert:
    @pytest.mark.asyncio
    async def test_upsert_calls_repo(self, servicer: VectorServiceImpl, mock_repo: AsyncMock) -> None:
        req = UpsertRequest(
            collection_name="test_col",
            points=[
                VectorPoint(id="1", fqn=Fqn(value="a"), text="hello"),
                VectorPoint(id="2", fqn=Fqn(value="b"), text="world"),
            ],
        )
        resp = await servicer.upsert(req)
        assert resp is not None
        # The collection's serving generation, at its model's width (ADR-199).
        mock_repo.ensure_collection.assert_called_once_with(
            "test_col", vector_size=model_for("test_col").dim, model_name=model_for("test_col").name,
        )
        mock_repo.upsert.assert_called_once()

    @pytest.mark.asyncio
    async def test_upsert_timeout_raises_unavailable(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        mock_repo.upsert.side_effect = ResponseHandlingException(TimeoutError("timeout"))
        req = UpsertRequest(
            collection_name="test_col",
            points=[VectorPoint(id="1", fqn=Fqn(value="a"), text="hello")],
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.upsert(req)
        assert exc_info.value.status == grpclib.const.Status.UNAVAILABLE

    @pytest.mark.asyncio
    async def test_upsert_404_invalidates_collection_cache(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        # Pre-populate the cache
        servicer._ensured_collections.add("test_col")

        mock_repo.upsert.side_effect = UnexpectedResponse(
            status_code=404, reason_phrase="Not Found", content=b"", headers=httpx.Headers({}),
        )
        req = UpsertRequest(
            collection_name="test_col",
            points=[VectorPoint(id="1", fqn=Fqn(value="a"), text="hello")],
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.upsert(req)
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND
        assert "test_col" not in servicer._ensured_collections


class TestSearch:
    @pytest.mark.asyncio
    async def test_search_returns_results(self, servicer: VectorServiceImpl) -> None:
        req = SearchRequest(
            collection_name="test_col",
            query_text="query",
            limit=5,
        )
        resp = await servicer.search(req)
        assert len(resp.results) == 1
        assert resp.results[0].score == 0.95

    @pytest.mark.asyncio
    async def test_search_empty_on_missing_collection(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        mock_repo.search.return_value = []
        req = SearchRequest(
            collection_name="nonexistent",
            query_text="query",
            limit=5,
        )
        resp = await servicer.search(req)
        assert len(resp.results) == 0

    @pytest.mark.asyncio
    async def test_search_connection_error_raises_unavailable(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        mock_repo.search.side_effect = ConnectionError("connection refused")
        req = SearchRequest(
            collection_name="test_col",
            query_text="query",
            limit=5,
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.search(req)
        assert exc_info.value.status == grpclib.const.Status.UNAVAILABLE

    @pytest.mark.asyncio
    async def test_search_with_point_id_skips_embedder(
        self,
        servicer: VectorServiceImpl,
        mock_repo: AsyncMock,
        mock_embedder: MagicMock,
    ) -> None:
        req = SearchRequest(
            collection_name="architecture_insights",
            point_id="abc-123",
            limit=10,
            filter={"project_id": "proj-1"},
        )
        resp = await servicer.search(req)

        # Embedder must NOT be touched on the point-id path.
        mock_embedder.embed_query_async.assert_not_called()
        # Repo gets the dedicated method, not the text-vector one.
        mock_repo.search.assert_not_called()
        mock_repo.search_by_point_id.assert_called_once_with(
            collection_name="architecture_insights",
            point_id="abc-123",
            limit=10,
            filter_conditions={"project_id": "proj-1"},
        )
        assert len(resp.results) == 2
        assert resp.results[0].score == 1.0
        assert resp.results[1].fqn.value == "neighbour-fqn"

    @pytest.mark.asyncio
    async def test_search_without_point_id_uses_embedder(
        self,
        servicer: VectorServiceImpl,
        mock_repo: AsyncMock,
        mock_embedder: MagicMock,
    ) -> None:
        req = SearchRequest(
            collection_name="test_col",
            query_text="query",
            limit=5,
        )
        await servicer.search(req)

        mock_embedder.embed_query_async.assert_called_once_with("query", "test_col", model_for("test_col"))
        mock_repo.search.assert_called_once()
        mock_repo.search_by_point_id.assert_not_called()


class TestDeleteCollection:
    @pytest.mark.asyncio
    async def test_delete_calls_repo(self, servicer: VectorServiceImpl, mock_repo: AsyncMock) -> None:
        resp = await servicer.delete_collection(
            DeleteCollectionRequest(collection_name="test_col")
        )
        assert resp is not None
        mock_repo.delete_collection.assert_called_once_with("test_col")

    @pytest.mark.asyncio
    async def test_delete_missing_collection_raises_not_found(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        mock_repo.delete_collection.side_effect = UnexpectedResponse(
            status_code=404, reason_phrase="Not Found", content=b"", headers=httpx.Headers({}),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_collection(
                DeleteCollectionRequest(collection_name="gone")
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND


class TestDeletePoints:
    @pytest.mark.asyncio
    async def test_delete_points_calls_repo(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import DeletePointsRequest

        mock_repo.delete_points = AsyncMock(return_value=3)
        req = DeletePointsRequest(
            collection_name="quality",
            point_ids=["aaa", "bbb", "ccc"],
        )
        resp = await servicer.delete_points(req)
        assert resp.deleted_count == 3
        mock_repo.delete_points.assert_called_once_with("quality", ["aaa", "bbb", "ccc"])

    @pytest.mark.asyncio
    async def test_delete_points_empty_list(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import DeletePointsRequest

        mock_repo.delete_points = AsyncMock(return_value=0)
        req = DeletePointsRequest(
            collection_name="quality",
            point_ids=[],
        )
        resp = await servicer.delete_points(req)
        assert resp.deleted_count == 0

    @pytest.mark.asyncio
    async def test_delete_points_error_raises_grpc(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import DeletePointsRequest

        mock_repo.delete_points = AsyncMock(
            side_effect=UnexpectedResponse(
                status_code=503, reason_phrase="Unavailable", content=b"", headers=httpx.Headers({}),
            ),
        )
        req = DeletePointsRequest(
            collection_name="quality",
            point_ids=["aaa"],
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_points(req)
        assert exc_info.value.status == grpclib.const.Status.UNAVAILABLE


class TestListPointHashes:
    """``list_point_hashes`` is PAGINATED: one call returns at most a page of
    hashes plus a scroll cursor. The pre-pagination unary shape carried every
    point hash of a project in one message — the same unbounded-response
    class that truncated the vectorize graph read on large projects."""

    @pytest.mark.asyncio
    async def test_page_passthrough_and_cursor(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import ListPointHashesRequest, ListPointHashesResponse
        from ai_council_shared.point_hashes import point_hashes

        mock_repo.list_point_hashes = AsyncMock(
            return_value=({"id-1": "h1", "id-2": "h2"}, "cursor-2"),
        )
        resp = await servicer.list_point_hashes(ListPointHashesRequest(
            collection_name="code_elements",
            project_id="proj-1",
            labels=["Class"],
            page_size=2,
            page_offset="cursor-1",
        ))
        # Read the way every writer reads it: the page's one document, through the bytes (ADR-219).
        assert point_hashes(ListPointHashesResponse().parse(bytes(resp))) == {"id-1": "h1", "id-2": "h2"}
        assert resp.next_page_offset == "cursor-2"
        kwargs = mock_repo.list_point_hashes.call_args.kwargs
        assert kwargs["limit"] == 2
        assert kwargs["offset"] == "cursor-1"

    @pytest.mark.asyncio
    async def test_zero_page_size_uses_default_and_huge_is_clamped(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import ListPointHashesRequest
        from vector_service.servicer import (
            _HASH_PAGE_SIZE_DEFAULT,
            _HASH_PAGE_SIZE_MAX,
        )

        mock_repo.list_point_hashes = AsyncMock(return_value=({}, ""))
        await servicer.list_point_hashes(ListPointHashesRequest(
            collection_name="quality", project_id="p",
        ))
        assert (
            mock_repo.list_point_hashes.call_args.kwargs["limit"]
            == _HASH_PAGE_SIZE_DEFAULT
        )

        await servicer.list_point_hashes(ListPointHashesRequest(
            collection_name="quality", project_id="p", page_size=10_000_000,
        ))
        assert (
            mock_repo.list_point_hashes.call_args.kwargs["limit"]
            == _HASH_PAGE_SIZE_MAX
        )

    @pytest.mark.asyncio
    async def test_exhausted_scroll_returns_empty_cursor(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import ListPointHashesRequest

        mock_repo.list_point_hashes = AsyncMock(return_value=({"id-9": "h9"}, ""))
        resp = await servicer.list_point_hashes(ListPointHashesRequest(
            collection_name="quality", project_id="p", page_offset="last",
        ))
        assert resp.next_page_offset == ""


class TestScrollPoints:
    """``scroll_points`` pages through EVERY point of a collection for the index reconcile
    (ADR-191): id, fqn, project and label, no vectors, a bounded page and a cursor — the shape
    ListPointHashes established for a response that grows with every project — and the page
    travels as one document, read here by the same codec the reconcile reads it with."""

    @pytest.mark.asyncio
    async def test_page_passthrough_and_cursor(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import ScrollPointsRequest

        mock_repo.scroll_points = AsyncMock(return_value=(
            [("id-1", "p::a", "p", "Class"), ("id-2", "", "p", "Function")], "cursor-2",
        ))
        resp = await servicer.scroll_points(ScrollPointsRequest(
            collection_name="code_elements", page_size=2, page_offset="cursor-1",
        ))

        from ai_council_shared.vector_scroll import decode_point_rows

        over_the_wire = type(resp)().parse(bytes(resp))
        assert [tuple(p) for p in decode_point_rows(over_the_wire.rows)] == [
            ("id-1", "p::a", "p", "Class"), ("id-2", "", "p", "Function"),
        ]
        assert resp.next_page_offset == "cursor-2"
        kwargs = mock_repo.scroll_points.call_args.kwargs
        assert (kwargs["limit"], kwargs["offset"]) == (2, "cursor-1")
        assert mock_repo.scroll_points.call_args.args == ("code_elements",)

    @pytest.mark.asyncio
    async def test_zero_page_size_uses_default_and_huge_is_clamped(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import ScrollPointsRequest
        from vector_service.servicer import _SCROLL_PAGE_SIZE_DEFAULT, _SCROLL_PAGE_SIZE_MAX

        mock_repo.scroll_points = AsyncMock(return_value=([], ""))
        empty = await servicer.scroll_points(ScrollPointsRequest(collection_name="quality"))
        assert mock_repo.scroll_points.call_args.kwargs["limit"] == _SCROLL_PAGE_SIZE_DEFAULT
        assert empty.rows == b"[]", "an empty page is a document of no points, never an empty field"

        await servicer.scroll_points(ScrollPointsRequest(
            collection_name="quality", page_size=10_000_000,
        ))
        assert mock_repo.scroll_points.call_args.kwargs["limit"] == _SCROLL_PAGE_SIZE_MAX

    @pytest.mark.asyncio
    async def test_a_store_that_fails_answers_a_grpc_status(
        self, servicer: VectorServiceImpl, mock_repo: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.vector.v1 import ScrollPointsRequest

        mock_repo.scroll_points = AsyncMock(
            side_effect=UnexpectedResponse(
                status_code=503, reason_phrase="Unavailable", content=b"", headers=httpx.Headers({}),
            ),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.scroll_points(ScrollPointsRequest(collection_name="quality"))
        assert exc_info.value.status == grpclib.const.Status.UNAVAILABLE
