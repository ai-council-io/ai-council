"""Unit tests for knowledge route helpers (_filter_knowledge_results).

The chunk-type mapping (formerly _TYPE_TO_CHUNK in this file) now lives
in `rag_service.knowledge_index`; see `tests/unit/test_rag/test_knowledge_index.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from ai_council_proto.ai_council.vector.v1 import SearchResponse

from api_gateway.routes.knowledge import _filter_knowledge_results

# ---------------------------------------------------------------------------
# Mock vector search response (mirrors proto SearchResponse)
# ---------------------------------------------------------------------------


@dataclass
class _MockFqn:
    value: str = ""


@dataclass
class _MockSearchResult:
    fqn: _MockFqn = field(default_factory=_MockFqn)
    score: float = 0.0
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass
class _MockSearchResponse:
    results: list[_MockSearchResult] = field(default_factory=list)


# ---------------------------------------------------------------------------
# _filter_knowledge_results
# ---------------------------------------------------------------------------


class TestFilterKnowledgeResults:
    """Filter vector search results to knowledge entries only."""

    def test_filters_to_knowledge_fqns(self) -> None:
        resp = _MockSearchResponse(
            results=[
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/decision/my-adr"),
                    score=0.95,
                    metadata={"title": "My ADR", "type": "decision"},
                ),
                _MockSearchResult(
                    fqn=_MockFqn("p::class/SomeClass"),
                    score=0.88,
                    metadata={"title": "SomeClass", "type": "class"},
                ),
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/note/my-note"),
                    score=0.80,
                    metadata={"title": "My Note", "type": "note"},
                ),
            ],
        )
        results = _filter_knowledge_results(cast("SearchResponse", resp), limit=10)
        assert len(results) == 2
        assert results[0]["fqn"] == "p::knowledge/decision/my-adr"
        assert results[1]["fqn"] == "p::knowledge/note/my-note"

    def test_respects_limit(self) -> None:
        resp = _MockSearchResponse(
            results=[
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/note/a"),
                    score=0.9,
                    metadata={"title": "A"},
                ),
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/note/b"),
                    score=0.8,
                    metadata={"title": "B"},
                ),
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/note/c"),
                    score=0.7,
                    metadata={"title": "C"},
                ),
            ],
        )
        results = _filter_knowledge_results(cast("SearchResponse", resp), limit=2)
        assert len(results) == 2

    def test_empty_results(self) -> None:
        resp = _MockSearchResponse(results=[])
        results = _filter_knowledge_results(cast("SearchResponse", resp), limit=10)
        assert results == []

    def test_no_knowledge_entries(self) -> None:
        resp = _MockSearchResponse(
            results=[
                _MockSearchResult(
                    fqn=_MockFqn("p::class/Foo"),
                    score=0.9,
                    metadata={},
                ),
            ],
        )
        results = _filter_knowledge_results(cast("SearchResponse", resp), limit=10)
        assert results == []

    def test_score_rounding(self) -> None:
        resp = _MockSearchResponse(
            results=[
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/note/x"),
                    score=0.87654321,
                    metadata={"title": "X", "type": "note"},
                ),
            ],
        )
        results = _filter_knowledge_results(cast("SearchResponse", resp), limit=10)
        assert results[0]["score"] == 0.877

    def test_metadata_extraction(self) -> None:
        resp = _MockSearchResponse(
            results=[
                _MockSearchResult(
                    fqn=_MockFqn("p::knowledge/decision/adr-1"),
                    score=0.9,
                    metadata={"title": "ADR-1", "type": "decision"},
                ),
            ],
        )
        results = _filter_knowledge_results(cast("SearchResponse", resp), limit=10)
        assert results[0]["title"] == "ADR-1"
        assert results[0]["type"] == "decision"


# ---------------------------------------------------------------------------
# KnowledgeCreate schema — upsert_by_title default
# ---------------------------------------------------------------------------


class TestKnowledgeCreateDefaults:
    """The UI 'Create' contract: a new entry is always created, never an upsert."""

    def test_upsert_by_title_defaults_false(self) -> None:
        # The UI posts a body that omits upsert_by_title entirely; the default
        # must stay False. If it ever flips to True, every UI 'Create' with a
        # duplicate (title, type) would silently overwrite an existing entry —
        # reintroducing the data-loss class this change fixed.
        from api_gateway.schemas.knowledge import KnowledgeCreate

        body = KnowledgeCreate.model_validate({"title": "My Note", "content": "x"})
        assert body.upsert_by_title is False

    def test_upsert_by_title_opt_in(self) -> None:
        from api_gateway.schemas.knowledge import KnowledgeCreate

        body = KnowledgeCreate.model_validate(
            {"title": "My Note", "content": "x", "upsert_by_title": True},
        )
        assert body.upsert_by_title is True
