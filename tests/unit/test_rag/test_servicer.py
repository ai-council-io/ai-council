"""Tests for RagServiceImpl."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    QueryRequest,
    SourceType,
)
from ai_council_shared.degradation import Fetched
from ai_council_shared.knowledge_visibility import NO_LINE
from rag_service.assembler import AssembledContext, ContextChunk
from rag_service.grpc_server import VectorFetch
from rag_service.router import QueryPath, RoutingDecision
from rag_service.servicer import RagServiceImpl


@pytest.fixture
def mock_inner() -> AsyncMock:
    inner = AsyncMock()
    inner.answer_question = AsyncMock(return_value={
        "answer": "Test answer",
        "sources": [
            {"fqn": "project://mod.py", "text": "source text", "score": 0.9},
        ],
    })
    inner._router = MagicMock()
    routing = RoutingDecision(
        path=QueryPath.HYBRID,
        confidence=0.8,
        reasoning="test",
        graph_queries=["traverse"],
        vector_queries=["semantic_search"],
    )
    inner._router.route.return_value = routing

    # Both halves report their own failure now (AF-102): the payload is wrapped in `Fetched`,
    # and the vector half's payload is a `VectorFetch` because it also reports what the
    # relevance floor refused. A double returning a bare list would type-check nowhere and
    # would let the servicer's unwrapping regress unnoticed.
    inner._fetch_graph_data = AsyncMock(return_value=Fetched.ok([
        {"node": {"fqn": "proj::mod", "type": "PythonModule"}, "properties": {"loc": "50"}},
    ]))
    inner._fetch_vector_data = AsyncMock(return_value=Fetched.ok(VectorFetch(rows=[
        {"id": "v1", "score": 0.85, "payload": {"fqn": "proj::cls", "text": "A class"}},
    ])))

    assembled = AssembledContext(
        chunks=[
            ContextChunk(
                source="graph",
                content="Node: proj::mod (type=PythonModule)",
                metadata={"fqn": "proj::mod"},
                relevance=0.8,
            ),
            ContextChunk(
                source="vector",
                content="A class",
                metadata={"fqn": "proj::cls"},
                relevance=0.85,
            ),
        ],
        total_tokens_estimate=50,
        query="test",
        routing=routing,
    )
    inner._assembler = AsyncMock()
    inner._assembler.assemble = AsyncMock(return_value=assembled)

    return inner


@pytest.fixture
def servicer(mock_inner: AsyncMock) -> RagServiceImpl:
    return RagServiceImpl(mock_inner)


class TestQuery:
    @pytest.mark.asyncio
    async def test_query_returns_answer(self, servicer: RagServiceImpl) -> None:
        req = QueryRequest(
            question="What is the architecture?",
            project_id="p1",
            include_sources=True,
        )
        resp = await servicer.query(req)
        assert resp.answer == "Test answer"
        assert len(resp.sources) == 1

    @pytest.mark.asyncio
    async def test_query_delegates_to_inner(self, servicer: RagServiceImpl, mock_inner: AsyncMock) -> None:
        req = QueryRequest(question="test", project_id="p1")
        await servicer.query(req)
        mock_inner.answer_question.assert_called_once_with(
            project_id="p1",
            question="test",
            use_cache=True,
            line=NO_LINE,
        )


# There is no LLM-error translation on this path any more. `LLMError` had one producer, the
# API-key `LLMClient`, removed with the substrate (ADR-072) — so the class it belonged to, the
# `except` in the servicer and `rag_service.errors.llm_error_to_grpc` all went with it. Nothing
# on the query path can now fail in a way only a provider can fail in.


class TestTheWireSaysWhichRetrieverFoundARow:
    """Carried off `GetContext` when that RPC was deleted (audit AF-140).

    This assertion used to live on `GetContext`, and when that RPC turned out to
    be dead the invariant was **its only witness on the wire**: nothing else
    asserted that a row two retrievers found reaches a caller labelled
    `SOURCE_TYPE_HYBRID`. `test_evidence_answer` checks the prose header
    (`[graph+vector | p::x]`), which is a different surface.

    Deleting dead code is cheap; deleting the last proof of a live invariant
    because it happened to sit in the dead file is not, and the two look
    identical in a diff. So the assertion moved to the surviving path rather
    than going with the RPC.

    On `Query` the verdict is reached differently and must still come out the
    same: `_extract_sources` emits `"graph+vector"`, which the servicer's type
    map does not recognise and therefore falls through to HYBRID — the fallback
    was written for this case years before anything could produce it (AF-21).
    """

    @pytest.mark.asyncio
    async def test_a_row_both_retrievers_found_reaches_the_caller_as_hybrid(
        self, servicer: RagServiceImpl, mock_inner: AsyncMock,
    ) -> None:
        mock_inner.answer_question = AsyncMock(return_value={
            "answer": "Test answer",
            "sources": [
                {"fqn": "proj::cls", "text": "A class", "score": 0.9,
                 "source": "graph+vector"},
            ],
        })
        resp = await servicer.query(QueryRequest(question="test", project_id="p1"))
        assert resp.sources[0].source_type == SourceType.HYBRID

    @pytest.mark.asyncio
    async def test_a_single_retriever_names_itself(
        self, servicer: RagServiceImpl, mock_inner: AsyncMock,
    ) -> None:
        """The control: without it, a map returning HYBRID for everything passes."""
        mock_inner.answer_question = AsyncMock(return_value={
            "answer": "a",
            "sources": [
                {"fqn": "proj::m", "text": "t", "score": 0.5, "source": "graph"},
                {"fqn": "proj::c", "text": "t", "score": 0.4, "source": "vector"},
            ],
        })
        resp = await servicer.query(QueryRequest(question="test", project_id="p1"))
        assert [s.source_type for s in resp.sources] == [
            SourceType.GRAPH, SourceType.VECTOR,
        ]
