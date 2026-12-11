"""The asker's line crosses rag-service to every knowledge read of `find_similar` and `ask_question` (ADR-233, BR-4.5b).

The vector index holds a point for every text of every line; graph-service names, for the line the question
states, which of them the asker gets (`visible_knowledge_fqns`). Until BR-4.5b-2 neither `FindSimilarRequest` nor
`QueryRequest` carried a line, so rag asked on none — every branch — while the listing beside it asked on the
agent's. These tests drive the REAL servicer with the proto request the gateway sends and read what reached the
graph stub: the visibility question, the knowledge attached to each code row of `find_similar` (defect 609e467c),
and the cache of `ask_question`, whose answer now depends on the line.

WHAT TURNS THESE RED: the servicer not reading a field of the line; a handler dropping it before the graph; the
enrichment of code rows built without it; the answer cache keyed without it.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.rag.v1 import FindSimilarRequest, QueryRequest
from ai_council_shared.knowledge_visibility import NO_LINE, ReaderLine
from rag_service.servicer import RagServiceImpl

from .test_enforcement import FakeFqn, FakeSearchResult, _fake_create_stub, _make_graph_stub, _make_vector_stub

_BASE = "0123456789abcdef0123456789abcdef01234567"
_LINE = ReaderLine(branch="feat/x", repo_id="r1", task_id="t1", base=_BASE)
_ENTRY = "p::knowledge/note/abc"


def _sent_lines(method: Any) -> set[tuple[str, str, str]]:  # noqa: ANN401
    """The (branch, repo_id, base) of every request ``method`` was awaited with."""
    assert method.await_count >= 1, "the read was not made at all"
    return {(call.args[0].branch, call.args[0].repo_id, call.args[0].base) for call in method.await_args_list}


@pytest.mark.asyncio
async def test_find_similar_asks_and_enriches_on_the_request_s_line() -> None:
    graph = _make_graph_stub(briefing_knowledge=[])
    hit = FakeSearchResult(fqn=FakeFqn(value=_ENTRY), text="t | note | body", score=0.99)
    servicer = RagServiceImpl(inner=MagicMock())
    with (
        patch("rag_service.enforcement.create_stub", _fake_create_stub),
        patch("rag_service.enforcement.GraphServiceStub", return_value=graph),
        patch("rag_service.enforcement.VectorServiceStub", return_value=_make_vector_stub(results=[hit])),
    ):
        await servicer.find_similar_implementations(FindSimilarRequest(
            project_id="p", description="a ledger", branch="feat/x", repo_id="r1", base=_BASE, task_id="t1",
        ))

    asked = graph.get_knowledge_batch.await_args.args[0]
    assert (asked.branch, asked.repo_id, asked.task_id, asked.base) == ("feat/x", "r1", "t1", _BASE)
    assert _sent_lines(graph.get_knowledge_for_briefing) == {("feat/x", "r1", _BASE)}, (
        "the knowledge attached to a code row is read on the line the matched knowledge is"
    )


@pytest.mark.asyncio
async def test_find_similar_with_no_line_asks_with_none() -> None:
    """Control: a request that states no line sends none — graph-service decides what that reads."""
    graph = _make_graph_stub(briefing_knowledge=[])
    hit = FakeSearchResult(fqn=FakeFqn(value=_ENTRY), text="t | note | body", score=0.99)
    with (
        patch("rag_service.enforcement.create_stub", _fake_create_stub),
        patch("rag_service.enforcement.GraphServiceStub", return_value=graph),
        patch("rag_service.enforcement.VectorServiceStub", return_value=_make_vector_stub(results=[hit])),
    ):
        await RagServiceImpl(inner=MagicMock()).find_similar_implementations(
            FindSimilarRequest(project_id="p", description="a ledger"),
        )
    asked = graph.get_knowledge_batch.await_args.args[0]
    assert (asked.branch, asked.repo_id, asked.task_id, asked.base) == ("", "", "", "")
    assert _sent_lines(graph.get_knowledge_for_briefing) == {("", "", "")}


@pytest.mark.asyncio
async def test_the_question_s_line_reaches_the_answer() -> None:
    inner = MagicMock()
    inner.answer_question = AsyncMock(return_value={"answer": "", "sources": []})
    await RagServiceImpl(inner=inner).query(QueryRequest(
        project_id="p", question="where is the ledger", branch="feat/x", repo_id="r1", base=_BASE, task_id="t1",
    ))
    assert inner.answer_question.await_args.kwargs["line"] == _LINE


def _answering_servicer() -> Any:  # noqa: ANN401
    from rag_service.assembler import ContextAssembler
    from rag_service.grpc_server import RAGServiceServicer
    from rag_service.router import QueryRouter

    return RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())


@pytest.mark.asyncio
async def test_the_answer_reads_the_vector_half_on_the_line() -> None:
    from rag_service.grpc_server import GraphFetch, VectorFetch
    from rag_service.relevance import LexicalCoverage

    servicer = _answering_servicer()
    vector = AsyncMock(return_value=MagicMock(entries=VectorFetch(), degraded=None))
    graph = AsyncMock(return_value=MagicMock(entries=GraphFetch(), degraded=None))
    with (
        patch.object(servicer, "_fetch_vector_data", vector),
        patch.object(servicer, "_fetch_graph_data", graph),
        patch.object(servicer, "_lexical_coverage", AsyncMock(return_value=LexicalCoverage())),
    ):
        await servicer.answer_question("p", "where is the ledger", use_cache=False, line=_LINE)
    assert vector.await_args is not None, "the vector half was not read"
    assert vector.await_args.kwargs["line"] == _LINE


@pytest.mark.asyncio
async def test_the_vector_half_asks_who_may_see_on_the_line() -> None:
    from rag_service import grpc_server

    graph = _make_graph_stub()
    with (
        patch.object(grpc_server, "create_stub", lambda *_a, **_k: (graph, object())),
        patch.object(grpc_server, "close_channel_safely", AsyncMock()),
    ):
        row = {"id": _ENTRY, "score": 0.9, "collection": "knowledge", "payload": {"fqn": _ENTRY, "text": "b"}}
        await grpc_server.RAGServiceServicer._keep_visible_knowledge(  # noqa: SLF001
            "p", [[row]], [], [], line=_LINE,
        )
    asked = graph.get_knowledge_batch.await_args.args[0]
    assert (asked.branch, asked.repo_id, asked.task_id, asked.base) == ("feat/x", "r1", "t1", _BASE)


def test_one_question_asked_on_two_lines_is_two_answers_in_the_cache() -> None:
    servicer = _answering_servicer()
    keys = {
        servicer._make_cache_key("p", "q", line)  # noqa: SLF001
        for line in (NO_LINE, _LINE, ReaderLine(branch="main"), ReaderLine(branch="feat/x", base="b" * 40))
    }
    assert len(keys) == 4, "an answer cached for one line was served to another"
    assert servicer._make_cache_key("p", "q", NO_LINE) == servicer._make_cache_key("p", "q", NO_LINE)  # noqa: SLF001
