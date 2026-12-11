"""A model carries every cosine bar of the knowledge collection, or none of them (KC-2.26).

Each bar over `architecture_insights` is a fact about the model that built the vectors, so each
lives in a per-model table: the relevance floor, the likely-duplicate bar, the pair-candidate bar,
the "similar entries" bar (`retrieval_floors`) and the bands a page prints (`rag_service.relevance`).
A model present in some tables and absent from others is half measured, and the half that is
missing fails differently in each place: `RELEVANCE_FLOOR` is read at import and raises `KeyError`
in every service that imports it, the bands print no word, the duplicate bars fall back to a number
that is not a measurement. This holds the tables to one population, derived from the modules rather
than listed here, and holds every model a collection is registered to inside it.
"""

from __future__ import annotations

import pytest
from ai_council_shared import embedding_model, retrieval_floors
from ai_council_shared.embedding_model import BGE_SMALL_EN, DEFAULT_MODEL, MULTILINGUAL_E5_LARGE
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION
from rag_service import relevance
from rag_service.relevance import describe_similarity, relevance_bands_for_model


def _knowledge_bar_tables() -> dict[str, dict[str, object]]:
    """Every per-model table of a cosine bar, found by its shape rather than by a list."""
    tables = {
        name: value
        for name, value in vars(retrieval_floors).items()
        if name.endswith("_BY_MODEL") and isinstance(value, dict)
    }
    tables.update({
        name: value
        for name, value in vars(relevance).items()
        if name.endswith("_BY_MODEL") and isinstance(value, dict)
    })
    return tables


def test_the_tables_are_found_and_the_bands_are_among_them() -> None:
    """The population the next test judges — a gate over an empty set would pass anything."""
    tables = _knowledge_bar_tables()
    assert len(tables) >= 5, sorted(tables)
    assert "_RELEVANCE_BANDS_BY_MODEL" in tables and "_DUPLICATE_WARNING_FLOOR_BY_MODEL" in tables


def test_every_table_names_the_same_models() -> None:
    tables = _knowledge_bar_tables()
    population = set().union(*(set(t) for t in tables.values()))
    missing = {name: sorted(population - set(t)) for name, t in tables.items() if population - set(t)}
    assert not missing, f"half-measured models — every bar or none: {missing}"


def test_every_model_a_collection_is_registered_to_carries_the_bars() -> None:
    population = set(_knowledge_bar_tables()["_RELEVANCE_FLOOR_BY_MODEL"])
    registered = {DEFAULT_MODEL.name, *(m.name for m in embedding_model._MODEL_BY_COLLECTION.values())}  # noqa: SLF001
    assert registered <= population, f"registered without its bars: {sorted(registered - population)}"


class TestTheSimilarEntriesBarIsTheModels:
    def test_each_model_has_its_measured_bar(self) -> None:
        """0.7 on bge-small; 0.84 on e5-large, the cosine with as many live pairs above it as
        bge-small has above 0.7 (KC-2.26 step 2)."""
        assert retrieval_floors.duplicate_warning_floor_for_model(BGE_SMALL_EN.name) == pytest.approx(0.7)
        assert retrieval_floors.duplicate_warning_floor_for_model(MULTILINGUAL_E5_LARGE.name) == pytest.approx(0.84)

    def test_an_unmeasured_model_borrows_nothing_lower_than_its_own_duplicate_bar(self) -> None:
        """Fewer warnings, never a number from another model's distribution."""
        name = "something/nobody-measured"
        assert retrieval_floors.duplicate_warning_floor_for_model(name) == (
            retrieval_floors.likely_duplicate_floor_for_model(name)
        )


class TestABandIsReadOnTheRowsOwnModel:
    def test_the_same_cosine_reads_differently_on_two_models(self) -> None:
        """0.85 is near the top of bge-small's answers and in the middle of e5-large's."""
        assert describe_similarity(0.85, BGE_SMALL_EN.name) == "strong"
        assert describe_similarity(0.85, MULTILINGUAL_E5_LARGE.name) == "typical"
        assert describe_similarity(0.80, MULTILINGUAL_E5_LARGE.name) == "weak"

    def test_an_unmeasured_model_gets_no_word(self) -> None:
        assert relevance_bands_for_model("something/nobody-measured") is None
        assert describe_similarity(0.9, "something/nobody-measured") == ""

    def test_a_code_row_and_a_knowledge_row_are_read_on_their_own_collections_models(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(
            embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
            KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
        )
        knowledge = embedding_model.model_for(KNOWLEDGE_COLLECTION).name
        code = embedding_model.model_for(CODE_ELEMENTS).name
        assert describe_similarity(0.85, knowledge) == "typical"
        assert describe_similarity(0.85, code) == "strong"


class TestThePageReadsEachRowOnItsModel:
    """`ask_question`'s page prints a word beside every cosine and says what the words mean."""

    @staticmethod
    def _page(monkeypatch: pytest.MonkeyPatch) -> str:
        from rag_service.assembler import AssembledContext, ContextChunk
        from rag_service.evidence_answer import build_evidence_answer
        from rag_service.relevance import RelevanceReport
        from rag_service.router import QueryPath, RoutingDecision

        monkeypatch.setitem(
            embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
            KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
        )
        rows = [
            ContextChunk(source="vector", content="k", relevance=0.02, metadata={
                "fqn": "p::knowledge/decision/a", "title": "An entry", "collection": KNOWLEDGE_COLLECTION,
                "similarity": 0.85,
            }),
            ContextChunk(source="vector", content="c", relevance=0.01, metadata={
                "fqn": "p::python_class/x.Y", "collection": CODE_ELEMENTS, "similarity": 0.85,
            }),
        ]
        context = AssembledContext(
            chunks=rows, total_tokens_estimate=0, query="q",
            routing=RoutingDecision(
                path=QueryPath.VECTOR, confidence=1.0, reasoning="", graph_queries=[], vector_queries=[],
            ),
            degraded=[], relevance=RelevanceReport(),
        )
        return build_evidence_answer("q", context).answer

    def test_the_same_cosine_gets_each_rows_own_word(self, monkeypatch: pytest.MonkeyPatch) -> None:
        page = self._page(monkeypatch)
        assert "sim 0.85 typical | An entry" in page, page
        assert "sim 0.85 strong | p::python_class/x.Y" in page, page

    def test_the_page_names_the_bands_of_both_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
        page = self._page(monkeypatch)
        assert "strong ≥ 0.87" in page and "strong ≥ 0.75" in page, page
