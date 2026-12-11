"""A `Query` reply that cannot be read degrades the way a failed `Query` call does (ADR-218).

The reply here is the one a graph-service older than ADR-218 sends: `rows` empty, because it fills
`records`, which no reader has any more. `query_rows` refuses it (`QueryRowsUnreadableError`). Six
readers turn a failed call into a declared degradation; each must turn this reply into the same one.
Found on `SimilarityHandler.find`, which failed whole because `_enrich_with_patterns` decoded the
reply after the `try` that handled the call. Where the decode sits is held for the whole tree by
`tests/unit/test_architecture/test_a_query_reply_is_decoded_inside_the_handling_of_its_call.py`;
this file holds the effect at the six readers that degrade.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from rag_service.assembler import ContextAssembler
from rag_service.enforcement import SimilarityHandler
from rag_service.grpc_server import RAGServiceServicer
from rag_service.router import QueryRouter
from review_service.graph_reader import GraphReviewStateReader

from tests.graph_query_doubles import query_reply

#: What graph-service before ADR-218 answers every `Query` with, as it arrives off the wire.
_BEFORE_ADR_218 = QueryResponse().parse(bytes(QueryResponse(columns=["fqn"])))

_LINE = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}


class _Graph:
    """Answers each `Query` with the next reply, then with the reply of an older graph-service."""

    def __init__(self, *replies: QueryResponse) -> None:
        self._replies = list(replies)
        self.asked: list[QueryRequest] = []

    async def query(self, request: QueryRequest, **_kw: Any) -> QueryResponse:  # noqa: ANN401
        self.asked.append(request)
        return self._replies.pop(0) if self._replies else _BEFORE_ADR_218


@pytest.mark.asyncio
async def test_pattern_enrichment_reports_itself_degraded() -> None:
    graph = _Graph()

    fetched = await SimilarityHandler()._enrich_with_patterns(  # noqa: SLF001
        graph, "pid", [{"fqn": "pid::class/A"}],  # type: ignore[arg-type]
    )

    assert graph.asked, "the enrichment never asked the graph, so nothing was tested"
    assert fetched.degraded is not None
    assert "ADR-218" in str(fetched.degraded)


@pytest.mark.asyncio
async def test_smell_neighbours_are_left_out_rather_than_failing_the_answer() -> None:
    graph = _Graph()
    servicer = RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())

    block = await servicer._fetch_smell_neighbors(graph, "pid", ["pid::smell/1"])  # type: ignore[arg-type]  # noqa: SLF001

    assert graph.asked
    assert block == ""


@pytest.mark.asyncio
async def test_a_line_s_identity_is_unreadable_naming_the_cause() -> None:
    identity = await GraphReviewStateReader(_Graph()).read_line_identity(**_LINE)  # type: ignore[arg-type]

    assert "ADR-218" in identity.unreadable_reason
    assert identity.unknown_reason == "", "an unreadable reply is not a line the graph does not know"


@pytest.mark.asyncio
async def test_a_line_s_review_state_is_unavailable_naming_the_cause() -> None:
    answer = await GraphReviewStateReader(_Graph()).read(**_LINE)  # type: ignore[arg-type]

    assert answer.was_reviewed is False
    assert "ADR-218" in answer.unavailable_reason


@pytest.mark.asyncio
async def test_the_review_queue_is_unlistable_naming_the_cause() -> None:
    queue = await GraphReviewStateReader(_Graph()).list_reviewed_lines("pid")  # type: ignore[arg-type]

    assert "ADR-218" in queue.unavailable_reason


@pytest.mark.asyncio
async def test_the_queue_survives_an_unreadable_count_and_says_it_was_not_counted() -> None:
    """The listing reads; the count behind it gets the older server's reply."""
    graph = _Graph(query_reply())

    queue = await GraphReviewStateReader(graph).list_reviewed_lines("pid")  # type: ignore[arg-type]

    assert len(graph.asked) == 2, "the count was never asked, so its failure was not tested"
    assert queue.unavailable_reason == ""
    assert queue.lines_total is None
