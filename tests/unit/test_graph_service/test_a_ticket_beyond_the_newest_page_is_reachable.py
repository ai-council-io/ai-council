"""Every ticket the graph holds can be reached from the Tickets page (ADR-203).

Measured 2026-10-12 on keycloak: 4 126 tickets in the graph, the page listed the newest 200 and
searched only those, and ticket #53368 — distilled, 235th from the top — could be neither scrolled
to nor found. The listing had a fixed `LIMIT`, no offset, no search and no total.

What holds now, on the listing itself:

* a page starts at any offset, the order (newest first, then the fqn) is total, so pages neither
  repeat nor skip a ticket;
* a number — "53368" or "#53368" — finds that ticket first (and a Jira key with that number),
  then numbers starting with it; a key — "KC-12", any case — finds that ticket first;
  anything else matches the subject or the assignee, case-insensitively;
* the total is the whole filter's; the status facet takes its SET and order from the base (no
  search, no status) and its counts from the search, so no chip moves or vanishes while the reader
  types or clicks — a chosen status stays on screen at zero.

The volume — ten times the largest ticket source — is held on a real Neo4j in
`tests/integration/test_the_tickets_page_reaches_every_ticket_at_ten_times_neo4j.py`.
"""
from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import tickets


class _Repo:
    """Answers the three questions the listing asks, and remembers how each was asked."""

    def __init__(
        self, *, rows: list[dict[str, Any]], total: int, statuses: list[dict[str, Any]],
    ) -> None:
        self._rows = rows
        self._total = total
        self._statuses = statuses
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.asked.append((cypher, params))
        if "AS total" in cypher:
            return [{"total": self._total}]
        if "AS tickets" in cypher:
            return self._statuses
        return self._rows

    def cypher_of(self, marker: str) -> tuple[str, dict[str, Any]]:
        for cypher, params in self.asked:
            if marker in cypher:
                return cypher, params
        raise AssertionError(f"no query carrying {marker!r} among {len(self.asked)}")

    @property
    def page(self) -> tuple[str, dict[str, Any]]:
        return self.cypher_of("RETURN t.fqn AS fqn")


def _row(n: int) -> dict[str, Any]:
    return {"fqn": f"p::ticket/github/{n}", "external_id": str(n), "subject": f"Ticket {n}"}


def _repo(**over: Any) -> _Repo:
    base: dict[str, Any] = {"rows": [_row(1)], "total": 4_126, "statuses": []}
    base.update(over)
    return _Repo(**base)


class TestAPageStartsAnywhere:
    async def test_the_offset_reaches_the_query_and_the_order_is_total(self) -> None:
        repo = _repo(rows=[_row(n) for n in range(100)])
        out = await tickets.list_tickets(repo, "p", limit=100, offset=200)
        cypher, params = repo.page
        assert "SKIP toInteger($offset)" in cypher
        assert params["offset"] == "200"
        assert cypher.rstrip().split("ORDER BY")[-1].split("SKIP")[0].strip() == (
            "t.updated_on DESC, t.fqn ASC"
        ), "without the fqn last, two tickets updated in one instant trade places between pages"
        assert out["total"] == 4_126
        assert out["has_more"] is True

    async def test_the_last_page_says_there_is_no_more(self) -> None:
        repo = _repo(rows=[_row(1)], total=201)
        out = await tickets.list_tickets(repo, "p", limit=100, offset=200)
        assert out["has_more"] is False


class TestATicketIsFoundByItsNumber:
    @pytest.mark.parametrize("typed", ["53368", "#53368", "  #53368 "])
    async def test_the_number_comes_first(self, typed: str) -> None:
        repo = _repo()
        await tickets.list_tickets(repo, "p", query=typed)
        cypher, params = repo.page
        assert (params["number"], params["keyed"]) == ("53368", "-53368")
        assert "t.external_id STARTS WITH $number" in cypher
        # A number is also the number of a Jira key: KC-53368 is "53368" said aloud.
        assert "t.external_id ENDS WITH $keyed" in cypher
        order = cypher.split("ORDER BY")[-1]
        assert order.strip().startswith(
            "CASE WHEN t.external_id = $number OR t.external_id ENDS WITH $keyed THEN 0 ELSE 1 END",
        ), "the exact number must lead: 53368 and KC-53368 before 533680"

    @pytest.mark.parametrize("typed", ["KC-12", "kc-12", "#KC-12"])
    async def test_a_key_is_found_as_an_id_not_as_text(self, typed: str) -> None:
        repo = _repo()
        await tickets.list_tickets(repo, "p", query=typed)
        cypher, params = repo.page
        assert params["number"] == "KC-12"
        assert "$text" not in cypher and "$keyed" not in cypher
        assert cypher.split("ORDER BY")[-1].strip().startswith(
            "CASE WHEN t.external_id = $number THEN 0 ELSE 1 END",
        )

    async def test_text_matches_the_subject_and_the_assignee(self) -> None:
        repo = _repo()
        await tickets.list_tickets(repo, "p", query="Organizations Domain")
        cypher, params = repo.page
        assert params["text"] == "organizations domain"
        assert "toLower(coalesce(t.subject, '')) CONTAINS $text" in cypher
        assert "toLower(coalesce(t.assignee, '')) CONTAINS $text" in cypher
        assert "$number" not in cypher

    async def test_no_query_means_no_search(self) -> None:
        repo = _repo()
        await tickets.list_tickets(repo, "p", query="   ")
        cypher, _ = repo.page
        assert "$text" not in cypher and "$number" not in cypher


class TestTheStatusFacet:
    async def test_a_chosen_status_narrows_the_page_but_not_its_own_facet(self) -> None:
        repo = _repo(statuses=[
            {"status": "Open", "base": 3_000, "tickets": 12},
            {"status": "Closed", "base": 1_122, "tickets": 0},
            {"status": None, "base": 4, "tickets": 1},
        ])
        out = await tickets.list_tickets(repo, "p", status="Closed", query="org")
        page, params = repo.page
        assert "t.status = $status" in page and params["status"] == "Closed"
        facet, _ = repo.cypher_of("AS tickets")
        assert "t.status = $status" not in facet, (
            "a facet counted inside its own filter shows one status — the rest vanish on a click"
        )
        where = facet.split(" RETURN ")[0]
        assert "$text" not in where, (
            "the facet's SET comes from the base: a search that empties a status must not take "
            "its chip away — the chosen one least of all"
        )
        assert "CASE WHEN" in facet and "$text" in facet, "the counts are what the search keeps"
        assert facet.rstrip().endswith("ORDER BY base DESC, status ASC"), (
            "ordered by the base, so the chips keep their places while the search changes"
        )
        assert out["statuses"] == [
            {"status": "Open", "tickets": 12},
            {"status": "Closed", "tickets": 0},
        ], "a status the search empties stays in the row at zero"
        assert out["base_total"] == 4_126, "the base counts the tickets without a status too"

    async def test_the_count_is_the_whole_filter_s(self) -> None:
        repo = _repo()
        await tickets.list_tickets(repo, "p", status="Open", query="53368")
        count, _ = repo.cypher_of("AS total")
        assert "t.status = $status" in count and "$number" in count
        assert "SKIP" not in count and "LIMIT" not in count
