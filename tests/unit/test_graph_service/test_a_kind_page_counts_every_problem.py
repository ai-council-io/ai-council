"""A page of one problem kind carries the kind's real count, and says where it starts and how long it is.

Before (defect `knowledge/note/ef2e77f19f394e2590d162fc83a31638`, measured 2026-11-17): the query ended
in `LIMIT 300` and the envelope said `total = len(problems)`, so `python:S7503` on ai_council answered
`total="300"` over 2 220 findings, and nothing past the 300th could be read at all.

The rows the fake store hands back are the shape `GET_PROBLEMS_BY_KIND_CYPHER` RETURNs, and
`TestTheQueryReturnsWhatTheReaderReads` pins that shape on the query text itself: a fake answers whatever
it is given, so without that pin the fixture would prove the mechanism against the author's belief about
the store (convention "A fixture standing in for another component's output is checked against that
output"). What the query does on a real Neo4j — the count, the slice, the order across pages — is
`tests/integration/test_a_kind_is_paged_through_every_problem_neo4j.py`.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, cast

from graph_service.domain.quality import (
    GET_PROBLEMS_BY_KIND_CYPHER,
    PROBLEMS_PAGE_DEFAULT,
    PROBLEMS_PAGE_MAX,
    KindPage,
    get_problems_by_kind,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

PID = "p"
OVERLAY = "p::overlay/branch/r1/feature-x"


def _row(i: int, origin: str = "base") -> dict[str, Any]:
    return {
        "source": "sonarqube", "severity": "low", "origin": origin,
        "origin_scope": PID if origin == "base" else OVERLAY,
        "message": f"Use asynchronous features in this function ({i}).", "title": "",
        "file_path": f"tests/test_{i}.py", "line": i, "rule": "python:S7503",
        "entities": [], "package": None, "blast_radius": 0,
    }


class _Store:
    """Answers the one row the query returns, and remembers the parameters it was asked with."""

    def __init__(self, total: int, page: list[dict[str, Any]], base_total: int | None = None) -> None:
        self.answer = [{
            "total": total, "base_total": total if base_total is None else base_total, "page": page,
        }]
        self.params: dict[str, Any] = {}

    async def query(self, _cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.params = params
        return self.answer


def _read(store: _Store, ask: KindPage, scopes: list[str] | None = None) -> dict[str, Any]:
    repo = cast("Neo4jRepository", store)
    return asyncio.run(get_problems_by_kind(repo, PID, ask, scopes=scopes))


class TestTheCountIsTheKindsNotThePages:
    def test_total_is_every_problem_of_the_kind(self) -> None:
        store = _Store(total=2220, page=[_row(i) for i in range(3)])

        out = _read(store, KindPage("python:S7503", offset=100, limit=3))

        assert out["total"] == 2220, "the envelope counted the page, not the kind"
        assert len(out["problems"]) == 3
        assert (out["offset"], out["limit"]) == (100, 3)

    def test_the_page_bounds_reach_the_query(self) -> None:
        store = _Store(total=2220, page=[])

        _read(store, KindPage("python:S7503", offset=100, limit=40))

        assert (store.params["start"], store.params["end"]) == (100, 140)
        assert store.params["kind"] == "python:S7503"

    def test_an_empty_kind_answers_zero(self) -> None:
        """Aggregation over nothing still yields one row; no row at all reads as the same zero."""
        no_row = _Store(total=0, page=[])
        no_row.answer = []
        for store in (_Store(total=0, page=[]), no_row):
            out = _read(store, KindPage("nothing-here"))
            assert (out["total"], out["problems"]) == (0, [])


class TestThePageIsBounded:
    def test_no_limit_takes_the_servers_page(self) -> None:
        store = _Store(total=5, page=[])

        out = _read(store, KindPage("python:S7503"))

        assert store.params["end"] - store.params["start"] == PROBLEMS_PAGE_DEFAULT
        assert out["limit"] == PROBLEMS_PAGE_DEFAULT

    def test_a_limit_past_the_ceiling_is_held_to_it_and_says_so(self) -> None:
        store = _Store(total=5, page=[])

        out = _read(store, KindPage("python:S7503", limit=10_000))

        assert store.params["end"] - store.params["start"] == PROBLEMS_PAGE_MAX
        assert out["limit"] == PROBLEMS_PAGE_MAX, "the answer must name the page it actually read"

    def test_a_negative_offset_reads_from_the_start(self) -> None:
        store = _Store(total=5, page=[])

        out = _read(store, KindPage("python:S7503", offset=-5, limit=2))

        assert store.params["start"] == 0
        assert out["offset"] == 0


class TestTheLinesAreCountedApart:
    """A sum over the base and a branch is a number over two populations (`GET_PROBLEM_KINDS_CYPHER`)."""

    def test_a_branch_read_names_each_lines_share(self) -> None:
        store = _Store(total=5, base_total=3, page=[_row(0), _row(1, "branch")])

        out = _read(store, KindPage("python:S7503"), scopes=[PID, OVERLAY])

        assert out["by_origin"] == {"base": 3, "branch": 2}
        assert out["branch_scoped"] is True

    def test_a_base_read_has_no_branch_share(self) -> None:
        out = _read(_Store(total=4, page=[]), KindPage("python:S7503"))

        assert out["by_origin"] == {"base": 4, "branch": 0}
        assert out["branch_scoped"] is False


class TestTheQueryReturnsWhatTheReaderReads:
    """The fixture above is checked against the producer: the query's own text."""

    def test_the_count_is_taken_over_every_row_and_the_page_is_a_slice_of_them(self) -> None:
        assert "size(rows) AS total" in GET_PROBLEMS_BY_KIND_CYPHER
        assert "AS base_total" in GET_PROBLEMS_BY_KIND_CYPHER
        assert "rows[$start..$end] AS page" in GET_PROBLEMS_BY_KIND_CYPHER
        assert not re.search(r"\bLIMIT\b", GET_PROBLEMS_BY_KIND_CYPHER), (
            "a LIMIT in the query caps the population the count is taken over"
        )

    def test_every_key_the_domain_reads_off_a_row_is_projected(self) -> None:
        for key in _row(0):
            assert re.search(rf"\b{key}: ", GET_PROBLEMS_BY_KIND_CYPHER), (
                f"the page row carries no `{key}` — the fixture invents it"
            )

    def test_the_order_ends_in_a_key_no_two_problems_share(self) -> None:
        """Without it two problems equal on every sort key swap places between two reads, and a
        reader paging through loses one and sees the other twice. A real Neo4j may keep such a tie
        stable by accident, so the walk in the integration test cannot be relied on to fail when
        this is removed — this assertion is what holds it."""
        orders = re.findall(r"ORDER BY ([^W]+?) WITH collect\(row\)", GET_PROBLEMS_BY_KIND_CYPHER)
        assert len(orders) == 1, f"the page order could not be read: {orders}"
        assert orders[0].rstrip().endswith("n.fqn, elementId(n)"), orders[0]
