"""Unit tests for the dynamic list_knowledge Cypher builder.

The builder consolidates four hand-written Cypher constants into one
parameterised function.  These tests pin its behaviour so future changes do
not silently re-introduce the per-path-multiplied / unbounded-output bug
that ADR-028's `check_conventions` fix and this commit address.
"""

from __future__ import annotations

import pytest
from graph_service.domain.knowledge.listing import LIST_TITLE_FILTER_SUBJECT, _build_list_knowledge_cypher
from graph_service.domain.knowledge.revision_select import chosen
from graph_service.domain.knowledge.rows import tag_needles


def _build(**overrides: object) -> tuple[str, str]:
    base: dict[str, object] = {
        "entry_type": None,
        "include_deleted": False,
        "name_match": "",
        "tags": [],
        "since": "",
        "limit": 0,
        "offset": 0,
    }
    base.update(overrides)
    return _build_list_knowledge_cypher(**base)  # type: ignore[arg-type]


class TestBaseQuery:
    def test_returns_page_and_count_cypher(self) -> None:
        page, count = _build()
        assert page.startswith("MATCH (k:KnowledgeEntry)")
        assert "ORDER BY k.updated_at DESC" in page
        assert "RETURN count(k) AS total" in count

    def test_no_skip_or_limit_when_unset(self) -> None:
        page, _ = _build()
        assert "SKIP" not in page
        assert "LIMIT" not in page

    def test_excludes_deleted_by_default(self) -> None:
        page, _ = _build()
        assert "k.deleted_at IS NULL" in page

    def test_includes_deleted_when_requested(self) -> None:
        page, count = _build(include_deleted=True)
        assert "k.deleted_at IS NULL" not in page
        assert "k.deleted_at IS NULL" not in count
        # Deleted-aware return clause ships the deleted_at field through.
        # (A text the reader's line deleted reads as deleted when that line deleted it — BR-4.4c.)
        assert "ELSE k.deleted_at END AS deleted_at" in page


class TestFilters:
    def test_type_filter_added_to_where(self) -> None:
        page, count = _build(entry_type="decision")
        assert "k.type = $type" in page
        assert "k.type = $type" in count

    def test_name_match_uses_case_insensitive_contains(self) -> None:
        """Still case-insensitive, but over the query's positions (AM-4.2, AF-30).

        The terms are pre-lowercased by the caller, so `toLower` stays on the property
        side only — `CONTAINS` itself does no folding.
        """
        page, _ = _build(name_match="adr-028")
        assert (
            "all(pos IN $name_positions "
            f"WHERE any(term IN pos WHERE {LIST_TITLE_FILTER_SUBJECT} CONTAINS term))"
        ) in page

    def test_since_filter(self) -> None:
        page, _ = _build(since="2026-04-01")
        assert "k.created_at >= $since" in page

    def test_tags_filter_matches_quoted_token(self) -> None:
        # Tags persist as a JSON-encoded string, so the Cypher must check
        # for the QUOTED tag to avoid prefix collisions ("foo" vs "foobar").
        # The quoting lives in `tag_needles` now — JSON's own, in both stored spellings.
        page, _ = _build(tags=["auth", "security"])
        # The tags of the text the reader's line sees (BR-4.4c).
        assert f"any(needle IN $tag_needles WHERE {chosen('tags', 'text')} CONTAINS needle)" in page
        assert tag_needles(["foo"]) == ['"foo"'], "quoted, so `foo` does not match `foobar`"

    def test_filters_combine_with_and(self) -> None:
        page, _ = _build(
            entry_type="decision",
            name_match="auth",
            since="2026-04-01",
            tags=["security"],
        )
        # All four filter clauses present, AND-joined.
        assert page.count(" AND ") >= 4


class TestPagination:
    def test_limit_only(self) -> None:
        page, _ = _build(limit=50)
        assert "LIMIT 50" in page
        assert "SKIP" not in page

    def test_offset_only(self) -> None:
        page, _ = _build(offset=20)
        assert "SKIP 20" in page
        assert "LIMIT" not in page

    def test_limit_and_offset(self) -> None:
        page, _ = _build(limit=25, offset=50)
        assert "SKIP 50" in page
        assert "LIMIT 25" in page


class TestCountQueryMirrorsPage:
    def test_count_uses_same_where_filters(self) -> None:
        page, count = _build(
            entry_type="changelog",
            name_match="rotation",
            tags=["security", "auth"],
            since="2026-04-01",
        )
        # Every WHERE clause in the page query must also appear in the count
        # query so total/has_more reflect the same filtered set.
        for clause in (
            "k.type = $type",
            "all(pos IN $name_positions "
            f"WHERE any(term IN pos WHERE {LIST_TITLE_FILTER_SUBJECT} CONTAINS term))",
            "k.created_at >= $since",
            "any(needle IN $tag_needles",
        ):
            assert clause in page
            assert clause in count

    def test_count_has_no_pagination(self) -> None:
        _, count = _build(limit=10, offset=20)
        assert "SKIP" not in count
        assert "LIMIT" not in count


@pytest.mark.parametrize("entry_type", [None, "decision", "note"])
def test_round_trip_smoke(entry_type: str | None) -> None:
    page, count = _build(entry_type=entry_type, limit=5)
    # Sanity: both queries are non-empty Cypher strings.
    assert page.strip()
    assert count.strip()
