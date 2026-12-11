"""The relevance floor is a fact about ONE model, and the code applied it to every collection.

The relevance floor 0.62 was measured on `BAAI/bge-small-en-v1.5`, whose live pairwise mean is
0.630. `intfloat/multilingual-e5-large` has a mean of 0.820 on the same corpus, so the same 0.62
would let essentially everything past — and `paraphrase-multilingual`, at 0.333, would have most
of a page cut away. Three models, one number, three different behaviours, and none of them
announced.

That is the fourth instance of the class `knowledge/decision/d8e9160e` §4 lists as "the three
failures without which a model change would have been silently broken". The first three were
closed (AF-270, AF-271). This one was still open, and it sits on the ONE path a per-collection
model change has to cross: `rag_service.grpc_server` filters every collection's rows with a
single module constant, inside a loop that already knows which collection it is reading.

The registry is already per-collection (`model_for`), so the fix is the shape the curator's bars
had (`likely_duplicate_floor_for_model`): resolve through the model — since ADR-199 the one the answer names —
and REFUSE to invent a number for a model nobody measured. The errors are asymmetric in the usual direction — a floor
carried across models is silent either way, while an unfiltered page that SAYS it is unfiltered
sends the reader somewhere real.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import SearchResponse, SearchResult
from ai_council_shared.embedding_model import (
    BGE_SMALL_EN,
    MULTILINGUAL_E5_LARGE,
    MULTILINGUAL_E5_SMALL,
)
from ai_council_shared.knowledge_visibility import NO_LINE
from ai_council_shared.retrieval_floors import relevance_floor_for_model
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from rag_service.relevance import RelevanceReport


class TestTheFloorResolvesThroughTheCollectionsModel:
    def test_the_incumbent_keeps_its_measured_floor(self) -> None:
        """The control. Zero here would mean the mechanism is off, not that it is careful."""
        assert relevance_floor_for_model(BGE_SMALL_EN.name) == pytest.approx(0.62)

    def test_there_is_no_floor_by_collection_to_read_instead_of_the_answer(self) -> None:
        """ADR-199: a bar looked up by collection is the registry's guess about a score it never
        saw — during a move the registry and the serving generation disagree. The registry module
        offers no such entry point, so no reader can take that road by accident."""
        from ai_council_shared import retrieval_floors

        by_collection = [
            name for name in dir(retrieval_floors)
            if name.endswith("_floor_for") or name in {"RELEVANCE_FLOOR", "DUPLICATE_WARNING_FLOOR"}
        ]
        assert by_collection == []

    def test_an_unmeasured_model_gets_no_floor_rather_than_the_incumbents(self) -> None:
        """The whole point. e5-small's distribution is not bge's, so 0.62 says nothing about it."""
        assert relevance_floor_for_model(MULTILINGUAL_E5_SMALL.name) is None
        assert relevance_floor_for_model("something/nobody-measured") is None

    def test_the_candidate_carries_the_floor_its_own_sweep_derived(self) -> None:
        """KC-2.26 step 2 (`knowledge/decision/755a74fc426048d9a9911818d432e9d3`): 0.03 below the
        weakest gold cosine of 72 questions (0.768). Not 0.62 carried across — on e5-large that
        would keep every row of the knowledge collection on every question."""
        assert relevance_floor_for_model(MULTILINGUAL_E5_LARGE.name) == pytest.approx(0.73)


class TestAnUnfilteredCollectionSaysSo:
    """A page that was not filtered must not read like a page that was."""

    def test_the_report_names_the_collection_and_why(self) -> None:
        said = RelevanceReport(unfiltered_collections=("architecture_insights",)).sentence()
        assert "architecture_insights" in said
        assert "not filtered" in said.lower()

    def test_a_normal_report_says_nothing_about_being_unfiltered(self) -> None:
        """Control. Without it the assertion above would pass on a sentence that always says it,
        and a warning shown on every page is a warning nobody reads."""
        said = RelevanceReport(
            best_refused=0.58, best_refused_fqn="x", refused_count=11,
        ).sentence()
        assert "not filtered" not in said.lower()
        assert "0.58" in said

    def test_an_untouched_report_still_says_nothing(self) -> None:
        assert RelevanceReport().sentence() == ""


class TestTheCallSiteActuallyResolvesPerCollection:
    """The half the sentence test cannot reach: does the SEARCH LOOP fill the field?

    Without this, `unfiltered_collections` is a field declared, rendered and never populated —
    the exact shape of "a computed signal must be rendered where it is read", one hop earlier.
    It drives the real `_fetch_vector_data` against a stub, the same harness the degradation
    tests use, because a fake that returns a report would only prove the fake.
    """

    @staticmethod
    def _servicer() -> Any:
        from rag_service.assembler import ContextAssembler
        from rag_service.grpc_server import RAGServiceServicer
        from rag_service.router import QueryRouter

        return RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())

    @staticmethod
    def _stub_returning(score: float, model: str) -> Any:
        """The real message: the floor is read off the model it names (ADR-199)."""
        response = SearchResponse(
            results=[SearchResult(id="1", fqn=Fqn(value="x"), score=score)], model=model,
        )
        stub = AsyncMock()
        stub.search = AsyncMock(return_value=response)
        return stub

    async def _fetch(self, score: float, model: str = BGE_SMALL_EN.name) -> Any:
        from rag_service.query_variants import expand_question
        from rag_service.router import QueryPath

        from tests.unit.test_rag.test_the_evidence_page_says_what_it_is import (
            _routing,
            fake_create_stub,
        )

        with (
            patch(
                "rag_service.grpc_server.create_stub",
                side_effect=fake_create_stub(VectorServiceStub=self._stub_returning(score, model)),
            ),
            patch("rag_service.grpc_server.close_channel_safely", AsyncMock()),
        ):
            return await self._servicer()._fetch_vector_data(  # noqa: SLF001 — the half under test
                "p", "q", expand_question("q"), _routing(QueryPath.VECTOR), line=NO_LINE,
            )

    @pytest.mark.asyncio
    async def test_a_measured_model_filters_and_claims_nothing_unfiltered(self) -> None:
        """CONTROL, and it is the load-bearing one: today every collection HAS a floor, so an
        empty tuple here proves the field is not simply always set."""
        fetched = await self._fetch(0.10)
        assert fetched.entries.relevance.unfiltered_collections == ()
        assert fetched.entries.rows == [], "0.10 is below every measured floor and must be cut"

    @pytest.mark.asyncio
    async def test_an_unmeasured_model_carries_the_rows_and_the_fact(self) -> None:
        """Every collection answers from a model nobody measured, and the same loop runs.

        e5-small: nobody measured its floor. (e5-large was this test's model until KC-2.26 step 2
        measured one; the property is about an unmeasured model, whichever that is.) The answer
        names it — since ADR-199 the floor is the answering model's, not the registry's.
        """
        from ai_council_shared.embedding_model import MULTILINGUAL_E5_SMALL

        fetched = await self._fetch(0.10, MULTILINGUAL_E5_SMALL.name)

        assert KNOWLEDGE_COLLECTION in fetched.entries.relevance.unfiltered_collections, (
            "the collection's model has no measured floor and the answer said nothing about it"
        )
        assert fetched.entries.rows, (
            "a 0.10 row was cut by a floor measured on a DIFFERENT model — that number describes "
            "another distribution and this is the silence the fix exists to end"
        )


class TestTheFloorIsTheAnsweringGenerationsModel:
    """ADR-199: the model travels with the cosine. During a move the registry in code and the
    generation serving a collection name different models, and the floor must be the one of the
    model that produced the score — `SearchResponse.model` — not the one the registry assumes."""

    async def _fetch(self, score: float, model: str) -> Any:
        return await TestTheCallSiteActuallyResolvesPerCollection()._fetch(score, model)  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_a_row_is_cut_by_the_floor_of_the_model_that_scored_it(self) -> None:
        """0.70 clears bge-small's 0.62 and not e5-large's 0.73. The registry says bge for every
        collection; the answer says e5 — the answer wins, so the row is cut."""
        fetched = await self._fetch(0.70, MULTILINGUAL_E5_LARGE.name)
        assert fetched.entries.rows == []
        assert fetched.entries.relevance.best_refused == pytest.approx(0.70)
        assert fetched.entries.relevance.floor == relevance_floor_for_model(MULTILINGUAL_E5_LARGE.name), (
            "the page must name the bar that refused the row, not the registry's"
        )
        assert fetched.entries.relevance.models[KNOWLEDGE_COLLECTION] == MULTILINGUAL_E5_LARGE.name, (
            "the page's sentence about the index must hear which model answered"
        )

    @pytest.mark.asyncio
    async def test_the_control_on_the_registered_model_keeps_it(self) -> None:
        fetched = await self._fetch(0.70, BGE_SMALL_EN.name)
        assert len(fetched.entries.rows) == 1
        assert fetched.entries.rows[0]["model"] == BGE_SMALL_EN.name, "the row carries its model on"

    @pytest.mark.asyncio
    async def test_an_answer_from_a_server_older_than_generations_falls_back_to_the_registry(self) -> None:
        fetched = await self._fetch(0.70, "")
        assert len(fetched.entries.rows) == 1
        assert fetched.entries.rows[0]["model"] == BGE_SMALL_EN.name
