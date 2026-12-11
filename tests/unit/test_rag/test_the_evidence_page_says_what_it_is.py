"""`ask_question` must not present an outage, or a shrug, as a fact (AF-102, AF-143, AF-101).

## Why these three belong in one file

They are one property with three parts. The audit's complaint was that an agent gets thirty-one
rows and cannot tell them from a find. Fixing that meant giving the reader a relevance signal
(AF-143) and a way to see what a row IS (AF-101) — and the moment a relevance bar exists, an
empty page becomes reachable, which makes a swallowed outage a FALSE statement rather than a
thin one (AF-102). Splitting them across files would let one be changed without the others.

## The measured limit, stated here because a test could otherwise imply otherwise

There is no cosine threshold that passes a real question and refuses a malformed one. Measured
on the live corpus over 21 queries: real questions score 0.667–0.789, off-corpus questions
0.578–0.666, and `zzqxplfhbwv nonexistent entity name` scores **0.738** — above a third of the
real ones, because "entity" and "name" are ordinary corpus vocabulary. Peak z-score and
top1-minus-top50 overlap just as badly. So nothing here asserts that a nonsense question comes
back empty; that would pin a behaviour the product does not have. What is asserted is that the
floor refuses what is below it, says so, and never claims emptiness on a failed read.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import SearchResponse, SearchResult
from ai_council_shared.degradation import Fetched
from ai_council_shared.embedding_model import BGE_SMALL_EN, model_for
from ai_council_shared.knowledge_visibility import NO_LINE
from ai_council_shared.retrieval_floors import relevance_floor_for_model
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from rag_service.assembler import AssembledContext, ContextAssembler, ContextChunk
from rag_service.evidence_answer import build_evidence_answer
from rag_service.grpc_server import GraphFetch, RAGServiceServicer, VectorFetch
from rag_service.relevance import RelevanceReport
from rag_service.router import QueryPath, QueryRouter, RoutingDecision

from tests.unit.grpc_stub_seam import fake_create_stub

#: The model the stubbed answers name, and its relevance floor — what the page is cut by (ADR-199).
#: Named rather than read from the registry: the absolute band below (0.50–0.667) was measured on
#: bge-small's twelve real questions, and since KC-2.26 the registry names e5-large for knowledge.
#: The page is cut by the ANSWER's model whatever the registry says, so naming bge here is exact.
_ANSWERING = BGE_SMALL_EN
_FLOOR = relevance_floor_for_model(_ANSWERING.name)
assert _FLOOR is not None, "the answering model has a measured floor"
RELEVANCE_FLOOR: float = _FLOOR


def _routing(path: QueryPath = QueryPath.HYBRID) -> RoutingDecision:
    return RoutingDecision(
        path=path,
        confidence=0.5,
        reasoning="test",
        graph_queries=["entity_context"],
        vector_queries=["semantic_search"],
    )


def _context(
    chunks: list[ContextChunk] | None = None,
    degraded: list[dict[str, str]] | None = None,
    relevance: RelevanceReport | None = None,
) -> AssembledContext:
    return AssembledContext(
        chunks=chunks or [],
        total_tokens_estimate=0,
        query="q",
        routing=_routing(),
        degraded=degraded or [],
        relevance=relevance or RelevanceReport(),
    )


class TestAFailedReadIsNeverServedAsEmptiness:
    """The inversion this project's own default convention makes dangerous.

    Agents are told to read an empty result as a fact about the index and never to fill it in
    from memory. That instruction is only safe while the system marks the cases where empty
    means "could not look".
    """

    def test_an_empty_page_after_a_failure_refuses_to_claim_emptiness(self) -> None:
        answer = build_evidence_answer(
            "how are conventions delivered",
            _context(degraded=[{"kind": "vector", "target": "vector:50053",
                                "detail": "connection refused"}]),
        ).answer
        assert "NOT ANSWERED" in answer
        assert "connection refused" in answer
        assert "Nothing in the knowledge base matched" not in answer

    def test_an_empty_page_with_no_failure_states_the_fact_plainly(self) -> None:
        """The control case. Without it the test above passes on an answer that never
        distinguishes the two, which is the state being fixed."""
        answer = build_evidence_answer("how are conventions delivered", _context()).answer
        assert "Nothing in the knowledge base matched" in answer
        assert "NOT ANSWERED" not in answer

    def test_a_page_that_has_rows_still_declares_a_partial_failure(self) -> None:
        """The half that survived produces rows, and they look like a complete answer.

        This is the subtler half of AF-102: an outage that takes one retriever out still
        returns a page, and a page with no banner reads as everything the project holds.
        """
        answer = build_evidence_answer(
            "q",
            _context(
                chunks=[ContextChunk(source="graph", content="Class: p::X",
                                     metadata={"fqn": "p::X"}, relevance=0.01)],
                degraded=[{"kind": "vector", "target": "v", "detail": "boom"}],
            ),
        ).answer
        assert "INCOMPLETE" in answer

    def test_the_markers_travel_beside_the_text_as_well(self) -> None:
        """Prose is for the person; the list is for the renderer that has a banner."""
        evidence = build_evidence_answer(
            "q", _context(degraded=[{"kind": "graph", "target": "g", "detail": "d"}]),
        )
        assert evidence.degraded == [{"kind": "graph", "target": "g", "detail": "d"}]


class TestTheHalvesThemselvesDeclareTheirFailure:
    """The SEAM, run for real against a dead peer.

    Written after a mutation proved the rest of this file vacuous for exactly this defect:
    removing both `degraded_marker` calls from `_fetch_vector_data` left all seventeen tests
    green, because every one of them either built an `AssembledContext` by hand or replaced
    the fetch wholesale. Both halves of the seam were green and the seam had no test — the
    same shape this repository recorded after 11 588 tests missed a total failure of analysis.
    """

    @staticmethod
    def _servicer() -> RAGServiceServicer:
        return RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())

    @staticmethod
    def _dead_stub() -> AsyncMock:
        stub = AsyncMock()
        stub.search = AsyncMock(side_effect=ConnectionError("connection refused"))
        stub.search_entities = AsyncMock(side_effect=ConnectionError("connection refused"))
        stub.get_entity_context = AsyncMock(side_effect=ConnectionError("connection refused"))
        return stub

    @pytest.mark.asyncio
    async def test_a_dead_vector_service_produces_a_marker(self) -> None:
        from rag_service.query_variants import expand_question

        with (
            patch(
                "rag_service.grpc_server.create_stub",
                side_effect=fake_create_stub(VectorServiceStub=self._dead_stub()),
            ),
            patch("rag_service.grpc_server.close_channel_safely", AsyncMock()),
        ):
            fetched = await self._servicer()._fetch_vector_data(
                "p", "q", expand_question("q"), _routing(QueryPath.VECTOR), line=NO_LINE,
            )
        assert fetched.entries.rows == []
        assert fetched.degraded is not None, (
            "the vector half swallowed an outage into an empty list — an agent reads that as "
            "'this project holds nothing about it' and acts on it"
        )
        assert "connection refused" in fetched.degraded["detail"]

    @pytest.mark.asyncio
    async def test_a_live_vector_service_produces_no_marker(self) -> None:
        """Control: a half that always declared a failure would pass the test above."""
        from rag_service.query_variants import expand_question

        stub = AsyncMock()
        stub.search = AsyncMock(return_value=SearchResponse(model=model_for(KNOWLEDGE_COLLECTION).name))
        with (
            patch(
                "rag_service.grpc_server.create_stub",
                side_effect=fake_create_stub(VectorServiceStub=stub),
            ),
            patch("rag_service.grpc_server.close_channel_safely", AsyncMock()),
        ):
            fetched = await self._servicer()._fetch_vector_data(
                "p", "q", expand_question("q"), _routing(QueryPath.VECTOR), line=NO_LINE,
            )
        assert fetched.degraded is None

    @pytest.mark.asyncio
    async def test_a_dead_graph_service_produces_a_marker(self) -> None:
        from rag_service.query_variants import expand_question

        with (
            patch(
                "rag_service.grpc_server.create_stub",
                side_effect=fake_create_stub(GraphServiceStub=self._dead_stub()),
            ),
            patch("rag_service.grpc_server.close_channel_safely", AsyncMock()),
        ):
            fetched = await self._servicer()._fetch_graph_data(
                "p", "q", expand_question("q"), _routing(QueryPath.GRAPH),
            )
        assert fetched.entries.rows == []
        assert fetched.degraded is not None
        assert "connection refused" in fetched.degraded["detail"]


class TestTheReaderCanTellRowsApart:
    """AF-101 plus the half of AF-143 that is achievable: a relevance signal that exists."""

    def test_a_knowledge_row_is_named_by_its_title_not_its_hash(self) -> None:
        chunk = ContextChunk(
            source="vector",
            content="body text",
            metadata={
                "fqn": "p::knowledge/decision/8bb9ad405a1d400f830ba37861a00a22",
                "title": "Expanding a lexical search needs a relevance rank",
                "type": "decision",
                "collection": "architecture_insights",
                "similarity": 0.78,
            },
            relevance=0.016,
        )
        answer = build_evidence_answer("q", _context(chunks=[chunk])).answer
        assert "Expanding a lexical search needs a relevance rank" in answer
        assert "knowledge" in answer, "the row does not say what KIND of thing it is"

    def test_the_cosine_survives_fusion_and_reaches_the_page(self) -> None:
        """`_fuse` overwrites `relevance` with the position weight, which is correct and is
        also how the only relevance number on the page was lost."""
        chunk = ContextChunk(
            source="vector", content="x",
            metadata={"fqn": "p::a", "similarity": 0.74}, relevance=0.016,
        )
        answer = build_evidence_answer("q", _context(chunks=[chunk])).answer
        assert "sim 0.74" in answer

    def test_a_structural_row_carries_no_similarity_rather_than_a_made_up_one(self) -> None:
        chunk = ContextChunk(
            source="graph", content="Class: p::a", metadata={"fqn": "p::a"}, relevance=0.016,
        )
        answer = build_evidence_answer("q", _context(chunks=[chunk])).answer
        assert "sim " not in answer

    def test_the_page_explains_what_the_bands_mean(self) -> None:
        """A number with no reference is what the fusion score already was."""
        chunk = ContextChunk(source="graph", content="x", metadata={"fqn": "a"}, relevance=0.1)
        answer = build_evidence_answer("q", _context(chunks=[chunk])).answer
        assert "strong" in answer and "typical" in answer

    @pytest.mark.asyncio
    async def test_the_assembler_keeps_the_payload_metadata(self) -> None:
        """AF-101: three keys used to survive and the rest of the payload was dropped."""
        context = await ContextAssembler(max_context_tokens=10_000).assemble(
            query="q",
            routing=_routing(QueryPath.VECTOR),
            vector_results=[{
                "id": "v1",
                "score": 0.81,
                "collection": "architecture_insights",
                "payload": {
                    "fqn": "p::knowledge/note/x",
                    "text": "body",
                    "title": "A written note",
                    "type": "note",
                    "chunk_type": "insight",
                },
            }],
        )
        metadata = context.chunks[0].metadata
        assert metadata["title"] == "A written note"
        assert metadata["type"] == "note"
        assert metadata["chunk_type"] == "insight"
        assert metadata["kind"] == "knowledge"
        assert metadata["similarity"] == pytest.approx(0.81)

    @pytest.mark.asyncio
    async def test_a_row_is_described_on_the_scale_of_the_model_that_scored_it(self) -> None:
        """ADR-199: 0.86 is "strong" on bge-small (0.75) and only "typical" on e5-large (0.83/0.87).
        Whatever the registry names, the row's model decides, and it rides from the search answer
        through the assembler to the page."""
        from ai_council_shared.embedding_model import MULTILINGUAL_E5_LARGE

        async def page(model: str) -> str:
            context = await ContextAssembler(max_context_tokens=10_000).assemble(
                query="q",
                routing=_routing(QueryPath.VECTOR),
                vector_results=[{
                    "id": "v1", "score": 0.86, "collection": "architecture_insights", "model": model,
                    "payload": {"fqn": "p::knowledge/note/x", "text": "body", "title": "A note"},
                }],
            )
            assert context.chunks[0].metadata["model"] == model, "the assembler dropped the row's model"
            return build_evidence_answer("q", context).answer

        on_e5 = await page(MULTILINGUAL_E5_LARGE.name)
        on_bge = await page(BGE_SMALL_EN.name)

        assert "sim 0.86 typical" in on_e5, on_e5
        assert "sim 0.86 strong" in on_bge, on_bge


class TestTheRelevanceFloor:
    """What the bar does, and — just as important — what it says it did."""

    def test_the_floor_sits_inside_the_band_the_measurement_allows(self) -> None:
        """An ABSOLUTE assertion, because the relative ones are self-referential.

        Written after a mutation set the floor to 0.99 and every other test in this class
        passed: they all compare against `RELEVANCE_FLOOR ± delta`, so any value satisfies
        them. A constant that only ever validates against itself is not validated.

        The band comes from the live measurement recorded in `rag_service.relevance`: the
        weakest real question of twelve scored **0.667**, so a floor at or above that starts
        refusing real answers; a floor at or below 0.50 refuses nothing at all on a corpus
        whose scores mostly sit in 0.48–0.79. Both ends are failures with names.
        """
        assert 0.50 < RELEVANCE_FLOOR < 0.667, (
            f"floor {RELEVANCE_FLOOR} is outside the measured-safe band: at/above 0.667 it "
            f"refuses the weakest real question measured; at/below 0.50 it refuses nothing. "
            f"Moving it means re-running the measurement, not editing this number."
        )

    @pytest.mark.asyncio
    async def test_a_row_at_the_weakest_real_question_score_is_kept(self) -> None:
        """Anchored to the measurement, not to the constant.

        0.667 is the lowest top-1 cosine any of the twelve real questions produced. A floor
        that refuses it is refusing a question the base can answer.
        """
        fetched = await self._fetch([("p::weakest-real", 0.667)])
        assert [r["payload"]["fqn"] for r in fetched.entries.rows] == ["p::weakest-real"]

    @pytest.mark.asyncio
    async def test_a_row_far_below_anything_measured_is_refused(self) -> None:
        fetched = await self._fetch([("p::noise", 0.40)])
        assert fetched.entries.rows == []

    @staticmethod
    def _servicer() -> RAGServiceServicer:
        return RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())

    @staticmethod
    def _stub(rows: list[tuple[str, float]]) -> AsyncMock:
        # The real message, naming the model a real vector-service names for these collections:
        # the floor under test is that model's (ADR-199).
        response = SearchResponse(
            results=[SearchResult(id=f, fqn=Fqn(value=f), text="text", score=s) for f, s in rows],
            model=_ANSWERING.name,
        )
        stub = AsyncMock()
        stub.search = AsyncMock(return_value=response)
        return stub

    async def _fetch(self, rows: list[tuple[str, float]]) -> Fetched[VectorFetch]:
        from rag_service.query_variants import expand_question

        with (
            patch(
                "rag_service.grpc_server.create_stub",
                side_effect=fake_create_stub(VectorServiceStub=self._stub(rows)),
            ),
            patch("rag_service.grpc_server.close_channel_safely", AsyncMock()),
        ):
            return await self._servicer()._fetch_vector_data(
                "p", "a real question", expand_question("a real question"),
                _routing(QueryPath.VECTOR), line=NO_LINE,
            )

    @pytest.mark.asyncio
    async def test_a_row_below_the_floor_does_not_reach_the_page(self) -> None:
        fetched = await self._fetch([("p::good", RELEVANCE_FLOOR + 0.1),
                                     ("p::poor", RELEVANCE_FLOOR - 0.1)])
        assert [r["payload"]["fqn"] for r in fetched.entries.rows] == ["p::good"]

    @pytest.mark.asyncio
    async def test_a_row_above_the_floor_does(self) -> None:
        """Control: a floor that refused everything would pass the test above."""
        fetched = await self._fetch([("p::good", RELEVANCE_FLOOR + 0.01)])
        assert [r["payload"]["fqn"] for r in fetched.entries.rows] == ["p::good"]

    @pytest.mark.asyncio
    async def test_the_near_miss_is_reported_rather_than_discarded(self) -> None:
        """The reason the bar is applied HERE, to the answer, and not at the source.

        "Nothing matched" and "rows were found and the nearest scored 0.58" send a reader to
        different next steps, and filtering at the source destroys the second one.
        """
        fetched = await self._fetch([("p::near", RELEVANCE_FLOOR - 0.02),
                                     ("p::far", RELEVANCE_FLOOR - 0.30)])
        report = fetched.entries.relevance
        assert fetched.entries.rows == []
        assert report.refused_count == 2
        assert report.best_refused == pytest.approx(RELEVANCE_FLOOR - 0.02)
        assert report.best_refused_fqn == "p::near"

    @pytest.mark.asyncio
    async def test_one_row_refused_by_several_probes_is_counted_once(self) -> None:
        """A question expands into several probes; the reader is owed distinct ROWS."""
        fetched = await self._fetch([("p::near", RELEVANCE_FLOOR - 0.02)])
        assert fetched.entries.relevance.refused_count == 1

    def test_the_empty_page_names_the_floor_and_the_nearest_miss(self) -> None:
        answer = build_evidence_answer(
            "a real question",
            _context(relevance=RelevanceReport(
                floor=RELEVANCE_FLOOR, best_refused=0.58, best_refused_fqn="p::near", refused_count=11,
            )),
        ).answer
        assert "0.58" in answer
        assert f"{RELEVANCE_FLOOR:.2f}" in answer
        assert "p::near" in answer

    def test_a_page_with_rows_also_mentions_what_fell_short(self) -> None:
        chunk = ContextChunk(source="graph", content="x", metadata={"fqn": "a"}, relevance=0.1)
        answer = build_evidence_answer(
            "q",
            _context(chunks=[chunk], relevance=RelevanceReport(
                best_refused=0.61, best_refused_fqn="p::near", refused_count=4,
            )),
        ).answer
        assert "0.61" in answer


class TestTheCacheDoesNotRememberAnOutage:
    @pytest.mark.asyncio
    async def test_a_degraded_answer_is_not_cached(self) -> None:
        """Otherwise the marker ages into a claim about a system that has since recovered."""
        redis = AsyncMock()
        redis.get = AsyncMock(return_value=None)
        servicer = RAGServiceServicer(
            router=QueryRouter(), assembler=ContextAssembler(), redis_client=redis,
        )
        boom = ConnectionError("connection refused")

        async def _dead_graph(*_a: Any, **_k: Any) -> Fetched[GraphFetch]:
            return Fetched(entries=GraphFetch(), degraded={"kind": "graph", "target": "g",
                                                 "detail": str(boom)})

        async def _dead_vector(*_a: Any, **_k: Any) -> Fetched[VectorFetch]:
            return Fetched(entries=VectorFetch(), degraded={"kind": "vector", "target": "v",
                                                            "detail": str(boom)})

        with (
            patch.object(servicer, "_fetch_graph_data", _dead_graph),
            patch.object(servicer, "_fetch_vector_data", _dead_vector),
        ):
            result = await servicer.answer_question("p", "a question", use_cache=True, line=NO_LINE)

        assert len(result["degraded"]) == 2
        assert "NOT ANSWERED" in result["answer"]
        redis.setex.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_healthy_answer_is_cached(self) -> None:
        """Control: a servicer that never caches would pass the test above."""
        redis = AsyncMock()
        redis.get = AsyncMock(return_value=None)
        servicer = RAGServiceServicer(
            router=QueryRouter(), assembler=ContextAssembler(), redis_client=redis,
        )

        async def _graph(*_a: Any, **_k: Any) -> Fetched[GraphFetch]:
            return Fetched.ok(GraphFetch(rows=[{"node": {"fqn": "p::x", "type": "Class"}}]))

        async def _vector(*_a: Any, **_k: Any) -> Fetched[VectorFetch]:
            return Fetched.ok(VectorFetch())

        with (
            patch.object(servicer, "_fetch_graph_data", _graph),
            patch.object(servicer, "_fetch_vector_data", _vector),
        ):
            await servicer.answer_question("p", "a question", use_cache=True, line=NO_LINE)

        redis.setex.assert_awaited_once()
