"""An empty multi-word listing explains itself instead of reading as "nothing is known".

AF-30 made `list_knowledge(name_match=…)` conjunctive, which is what makes its answers
precise — and also what makes an honest empty answer more common. That matters more here than
on any other surface: the KB-first gate makes this listing the FIRST call of an agent's turn,
and "no matching entries" is routinely read as "the project knows nothing about this", after
which the agent builds a parallel to something that already exists. The same inversion the
degraded markers of AM-1.6.b exist to prevent.

So the server says how many entries a looser reading would have found, and which words it
required. Both facts come from the server: a renderer re-splitting the query would be a
second expansion implementation in a second service, free to describe a different question to
the same caller.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.knowledge.listing import list_knowledge


class _FakeRepo:
    """Answers the page with nothing and the two counts with what the test asks for."""

    def __init__(self, *, page_rows: list[dict[str, Any]], loose_total: int) -> None:
        self._page_rows = page_rows
        self._loose_total = loose_total
        self.cyphers: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        self.cyphers.append(cypher)
        if "count(k) AS total" in cypher:
            if "any(pos IN $name_positions" in cypher:
                return [{"total": self._loose_total}]
            return [{"total": len(self._page_rows)}]
        return self._page_rows

    @property
    def loose_counts(self) -> int:
        return sum(
            1 for c in self.cyphers
            if "any(pos IN $name_positions" in c and "count(k) AS total" in c
        )


def _row(title: str) -> dict[str, Any]:
    return {
        "fqn": f"p1::knowledge/note/{title}", "type": "note", "title": title,
        "format": "markdown", "tags": "[]", "created_at": "2026-08-01",
        "updated_at": "2026-08-01", "author_ids": "[]", "linked_count": 0,
    }


@pytest.mark.asyncio
class TestTheHintAppearsExactlyWhereItIsNeeded:
    async def test_an_empty_multiword_page_reports_the_looser_count(self) -> None:
        repo = _FakeRepo(page_rows=[], loose_total=7)
        result = await list_knowledge(
            repo,  # type: ignore[arg-type]
            "p1", name_match="response budget", limit=20,
        )
        assert result["entries"] == []
        assert result["partial_total"] == 7
        assert result["name_words"] == ["response", "budget"]

    async def test_the_words_are_the_callers_own_not_the_invented_variants(self) -> None:
        """`db` expands to `database`; the caller asked for `db`, so that is what is said."""
        repo = _FakeRepo(page_rows=[], loose_total=3)
        result = await list_knowledge(
            repo,  # type: ignore[arg-type]
            "p1", name_match="db user", limit=20,
        )
        assert result["name_words"] == ["db", "user"]

    async def test_a_non_empty_page_needs_no_explanation(self) -> None:
        repo = _FakeRepo(page_rows=[_row("response budget of the curator page")], loose_total=7)
        result = await list_knowledge(
            repo,  # type: ignore[arg-type]
            "p1", name_match="response budget", limit=20,
        )
        assert "partial_total" not in result
        assert repo.loose_counts == 0, (
            "the extra round-trip fired on a page that answered the question"
        )

    async def test_a_single_word_query_has_no_looser_reading(self) -> None:
        """One position: `any` and `all` are the same predicate, so there is nothing to say."""
        repo = _FakeRepo(page_rows=[], loose_total=99)
        result = await list_knowledge(
            repo,  # type: ignore[arg-type]
            "p1", name_match="budget", limit=20,
        )
        assert "partial_total" not in result
        assert repo.loose_counts == 0

    async def test_nothing_matching_even_one_word_stays_silent(self) -> None:
        """"0 entries match some of it" is noise: the strict answer already said it all."""
        repo = _FakeRepo(page_rows=[], loose_total=0)
        result = await list_knowledge(
            repo,  # type: ignore[arg-type]
            "p1", name_match="frobnicator widget", limit=20,
        )
        assert "partial_total" not in result
        assert "name_words" not in result
        assert repo.loose_counts == 1

    async def test_an_empty_listing_with_no_filter_asks_nothing_extra(self) -> None:
        repo = _FakeRepo(page_rows=[], loose_total=0)
        result = await list_knowledge(repo, "p1", limit=20)  # type: ignore[arg-type]
        assert "partial_total" not in result
        assert repo.loose_counts == 0
