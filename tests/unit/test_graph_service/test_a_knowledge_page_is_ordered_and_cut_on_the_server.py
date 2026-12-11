"""The Knowledge page reads the base one ordered page at a time (ADR-203).

Measured 2026-10-12 on keycloak (3 251 listed entries): the page fetched the WHOLE listing —
3.36 MB, 2.3 s through the gateway — and then kept every entry in the DOM, so each keystroke in
its search box blocked the browser for ~1.1 s and opening an entry for ~3.5 s. The browser half is
fixed in the UI; this file holds the server half, which is what makes the page's cost independent
of the base's size:

* the ORDER the person picks is applied by the server, with the fqn as the last key, so SKIP/LIMIT
  pages neither repeat nor skip an entry between two requests;
* the page is CUT before it is enriched — the per-entry OPTIONAL MATCHes (links, branches,
  contradictions) used to run for every matching entry and only then be sorted and limited, so a
  page of 100 still cost the whole base;
* a search can also reach TAGS (`match_tags`), the half the browser used to compute over the
  whole base it no longer holds;
* the type facets and the base size are counted by aggregation over the whole filter, not over
  the page that happens to be returned.

What it does NOT hold: the time a query takes. That is measured on a real Neo4j at ten times the
largest measured base in `tests/integration/test_a_knowledge_page_holds_at_ten_times_the_base_neo4j.py`.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge.listing import (
    KNOWLEDGE_SORT_KEYS,
    _build_list_knowledge_cypher,
    _build_type_facets_cypher,
    list_knowledge,
)
from graph_service.domain.knowledge.queries import KNOWLEDGE_CONTRADICTIONS_PROJECTION
from graph_service.domain.knowledge.revision_select import CHOICE_IS_LIVE, REVISED_TEXT


def _without_the_choice(cypher: str) -> str:
    """The page with the text's choice (`revision_select.REVISED_TEXT`, and the line's deletion it judges,
    `CHOICE_IS_LIVE`; BR-4.4c) left out: they order and match the texts of one entry inside their own subqueries,
    which are no clauses of the page's."""
    return cypher.replace(CHOICE_IS_LIVE, "true").replace(REVISED_TEXT, "null")


def _build(**overrides: object) -> tuple[str, str]:
    base: dict[str, object] = {
        "entry_type": None,
        "include_deleted": False,
        "name_match": "",
        "tags": [],
        "since": "",
        "limit": 100,
        "offset": 0,
    }
    base.update(overrides)
    return _build_list_knowledge_cypher(**base)  # type: ignore[arg-type]


def _order_clauses(cypher: str) -> list[str]:
    """Every ORDER BY clause of the page, up to the next keyword that ends it — not the supersession's own, which
    orders the texts of another entry inside its subquery (`KNOWLEDGE_CONTRADICTIONS_PROJECTION`)."""
    clauses = []
    cypher = _without_the_choice(cypher.replace(KNOWLEDGE_CONTRADICTIONS_PROJECTION, "[] AS contradictions"))
    for part in cypher.split("ORDER BY ")[1:]:
        end = len(part)
        for stop in (" SKIP ", " LIMIT ", " OPTIONAL MATCH", " WITH ", " RETURN "):
            at = part.find(stop)
            if at != -1:
                end = min(end, at)
        clauses.append(part[:end].strip())
    return clauses


class TestTheOrderIsTheServers:
    @pytest.mark.parametrize("sort_by", sorted(KNOWLEDGE_SORT_KEYS))
    @pytest.mark.parametrize("sort_desc", [True, False])
    def test_every_order_ends_on_the_fqn(self, sort_by: str, sort_desc: bool) -> None:
        page, _ = _build(sort_by=sort_by, sort_desc=sort_desc)
        clauses = _order_clauses(page)
        assert clauses, f"no ORDER BY in {page!r}"
        for clause in clauses:
            assert clause.endswith("k.fqn ASC"), (
                f"{clause!r}: without the fqn as the last key two entries with one timestamp, title "
                "or type trade places between requests, and SKIP/LIMIT repeat one and drop the other"
            )
            direction = "DESC" if sort_desc else "ASC"
            primary = clause.removesuffix("k.fqn ASC").rstrip().rstrip(",")
            assert primary.endswith(direction), clause

    def test_the_default_is_newest_first(self) -> None:
        page, _ = _build()
        assert _order_clauses(page)[0].startswith("k.updated_at DESC"), (
            "recency is this listing's declared contract for every caller that names no order"
        )

    def test_a_title_order_folds_case(self) -> None:
        page, _ = _build(sort_by="title", sort_desc=False)
        assert _order_clauses(page)[0].startswith(f"{KNOWLEDGE_SORT_KEYS['title']} ASC")
        assert KNOWLEDGE_SORT_KEYS["title"].startswith("toLower(coalesce(")

    def test_an_order_nobody_declared_is_refused(self) -> None:
        with pytest.raises(ValueError, match="sort_by"):
            _build(sort_by="linked_count")


class TestThePageIsCutBeforeItIsEnriched:
    def test_the_limit_comes_before_the_first_optional_match(self) -> None:
        page = _without_the_choice(_build(limit=100, offset=200)[0])
        cut = page.find("LIMIT 100")
        enrich = page.find("OPTIONAL MATCH")
        assert cut != -1 and enrich != -1, page
        assert cut < enrich, (
            "the per-entry OPTIONAL MATCHes run for every entry the WHERE matched unless the page "
            "is cut first — a page of 100 cost the whole base"
        )
        assert page.find("SKIP 200") < enrich

    def test_the_enriched_rows_are_put_back_in_order(self) -> None:
        page, _ = _build(sort_by="title", sort_desc=False)
        # Aggregating WITH clauses do not keep row order, so the page is ordered again at the end.
        assert page.rstrip().split("RETURN")[-1].count("ORDER BY") == 1

    def test_an_unbounded_read_is_still_ordered(self) -> None:
        page, _ = _build(limit=0, offset=0)
        assert "LIMIT" not in page and "SKIP" not in page
        assert _order_clauses(page), page


class TestASearchCanReachTags:
    def test_a_tag_substring_joins_the_title_filter_when_asked(self) -> None:
        page, count = _build(name_match="gzip", match_tags=True)
        for cypher in (page, count):
            assert "$name_positions" in cypher
            assert "$tag_substrings" in cypher
            assert " OR " in cypher, "title OR tag — the box says 'Search titles or tags'"

    def test_without_the_flag_a_search_reads_titles_only(self) -> None:
        page, count = _build(name_match="gzip")
        assert "$tag_substrings" not in page
        assert "$tag_substrings" not in count

    def test_no_search_means_no_tag_predicate(self) -> None:
        page, _ = _build(match_tags=True)
        assert "$tag_substrings" not in page


class TestTypeFacetsCountTheWholeFilter:
    def test_the_type_filter_is_left_out_of_its_own_facet(self) -> None:
        facets = _build_type_facets_cypher(
            entry_type="note", include_deleted=False, name_match="gzip", tags=[], since="",
            match_tags=True,
        )
        assert "k.type = $type" not in facets, (
            "a facet counted inside its own filter shows one badge — the others vanish under the "
            "cursor as soon as one is clicked"
        )
        assert "$name_positions" in facets and "$tag_substrings" in facets
        assert "LIMIT" not in facets and "SKIP" not in facets

    def test_no_search_counts_every_entry_as_a_hit(self) -> None:
        facets = _build_type_facets_cypher(
            entry_type=None, include_deleted=False, name_match="", tags=[], since="",
        )
        assert "$name_positions" not in facets


def _repo(page_rows: list[dict[str, Any]], facet_rows: list[dict[str, Any]]) -> AsyncMock:
    async def query(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if "AS base" in cypher and "AS hits" in cypher:
            return facet_rows
        if "OPTIONAL MATCH (k)-[r:DOCUMENTS]" in cypher:
            return page_rows
        if "RETURN count(k) AS total" in cypher:
            return [{"total": sum(int(r["hits"]) for r in facet_rows)}]
        return []

    repo = AsyncMock()
    repo.query.side_effect = query
    return repo


def _row(fqn: str, type_: str) -> dict[str, Any]:
    return {"fqn": fqn, "type": type_, "title": fqn, "format": "markdown", "tags": "[]"}


class TestTheEnvelopeComesFromTheWholeFilter:
    async def test_type_counts_and_base_size_are_not_read_off_the_page(self) -> None:
        # Two notes on the page; the filter holds three, and the base holds fifteen entries.
        repo = _repo(
            page_rows=[_row("p::knowledge/note/a", "note"), _row("p::knowledge/note/b", "note")],
            facet_rows=[
                {"type": "note", "base": 10, "hits": 3},
                {"type": "diagram", "base": 5, "hits": 0},
            ],
        )
        result = await list_knowledge(
            repo, "p", "note", name_match="gzip", match_tags=True, limit=2, offset=0,
        )
        assert result["by_type"] == {"note": 3, "diagram": 0}, (
            "a type the search leaves empty stays on the row with 0 — and the count is the "
            "filter's, not the page's"
        )
        assert result["base_total"] == 15
        assert result["total"] == 3
        assert result["has_more"] is True

    async def test_without_a_type_filter_the_total_is_every_hit(self) -> None:
        repo = _repo(
            page_rows=[_row("p::knowledge/note/a", "note")],
            facet_rows=[
                {"type": "note", "base": 10, "hits": 3},
                {"type": "diagram", "base": 5, "hits": 2},
            ],
        )
        result = await list_knowledge(repo, "p", None, name_match="gzip", limit=1)
        assert result["total"] == 5
        assert result["base_total"] == 15
