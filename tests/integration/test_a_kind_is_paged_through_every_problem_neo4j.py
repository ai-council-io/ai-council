"""One problem kind, read page by page on a real Neo4j at ten times the volume measured on keycloak.

What grows here, from `tests/scale_profile.py`: the problems of ONE kind, which at most are every problem
of one project — keycloak's 7 125, so 71 250 here. Before the fix (defect
`knowledge/note/ef2e77f19f394e2590d162fc83a31638`, 2026-11-17) the query ended in `LIMIT 300` and the
answer called the page's own length the total, so any kind past 300 read as exactly 300 and nothing past
the 300th row could be read at all.

The properties, and what each is red on:

1. **The count is the kind's.** `total` equals every planted problem of the kind — not of another kind, not
   of another project (both planted as controls). Red on the pre-fix query (300) and on a count taken over
   the page instead of the rows (`size(page)`).
2. **The page is where the offset puts it.** The first page opens with the planted high-severity
   problems, which were written last; the last page is short; a page past the end is empty and still
   names the total.
3. **A walk through every page sees every problem once** — on a kind whose problems are equal on every
   sort key but the last, so only the tie-break orders them.

What this cannot see: whether the tie-break is NEEDED on this Neo4j. Without it a store may still return
equal rows in a stable order by accident, and the walk would pass. What holds the tie-break is the
structural assertion in `tests/unit/test_graph_service/test_a_kind_page_counts_every_problem.py`.

The label index the query relies on is created the way the product's write path creates it
(`_ensure_label_index`), not by this file's own Cypher. The timing prints with `-s` and is not asserted:
a deadline on a shared machine measures the machine.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.quality import KindPage, get_problems_by_kind
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, PROBLEMS_IN_ONE_PROJECT

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "cccccccc-1111-2222-3333-444444444444"
OTHER_PROJECT = "dddddddd-1111-2222-3333-444444444444"
KIND = "python:S7503"
PROBLEMS = HEADROOM * PROBLEMS_IN_ONE_PROJECT
#: The worst of the kind: the first page must open with them, whatever order the store wrote them in.
HIGH = 50
#: Controls the count must leave out: another kind in this project, the same kind in another project.
OTHER_KIND = 500
SAME_KIND_ELSEWHERE = 1_000
#: The walk: equal on severity, blast, file, line and line of development — only the tie-break orders them.
TIED = 1_000
TIED_KIND = "tied_kind"
WALK_PAGE = 97

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo._ensure_label_index("Finding")  # noqa: SLF001 — what the write path creates
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _plant(
    graph: Neo4jRepository, pid: str, kind: str, n: int, *, high: int = 0, tied: bool = False,
) -> None:
    """`n` findings of `kind`; the last `high` of them high-severity, the rest low.

    The high ones are written LAST, so a page that opens with them was ordered, not read back in the
    order of writing. A tied set shares one file and line, so nothing but the tie-break separates it.
    """
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (:Finding:Entity {project_id: $pid, "
        "  fqn: $pid + '::finding/' + $kind + '/' + toString(i), "
        "  rule_id: $kind, source: 'sonarqube', "
        "  severity: CASE WHEN i >= $n - $high THEN 'high' ELSE 'low' END, "
        "  message: 'problem ' + toString(i), "
        "  file_path: CASE WHEN $tied THEN 'tests/tied.py' "
        "    ELSE 'tests/test_' + toString(i % 2000) + '.py' END, "
        "  line: CASE WHEN $tied THEN 1 ELSE i % 400 END})",
        n=n, pid=pid, kind=kind, high=high, tied=tied,
    )


async def _page(graph: Neo4jRepository, kind: str, offset: int, limit: int) -> dict[str, Any]:
    started = time.perf_counter()
    out = await get_problems_by_kind(graph, PID, KindPage(kind, offset, limit))
    print(f"  {kind} offset={offset} limit={limit}: {time.perf_counter() - started:.2f} s")  # noqa: T201
    return out


async def test_the_count_and_every_page_of_a_kind_ten_times_keycloaks(graph: Neo4jRepository) -> None:
    await _plant(graph, PID, KIND, PROBLEMS, high=HIGH)
    await _plant(graph, PID, "python:S1192", OTHER_KIND)
    await _plant(graph, OTHER_PROJECT, KIND, SAME_KIND_ELSEWHERE)

    first = await _page(graph, KIND, 0, 500)
    assert first["total"] == PROBLEMS, (
        f"total {first['total']} for {PROBLEMS} problems — the count is not the kind's"
    )
    assert first["by_origin"] == {"base": PROBLEMS, "branch": 0}
    assert len(first["problems"]) == 500
    assert [p["severity"] for p in first["problems"][:HIGH]] == ["high"] * HIGH
    assert first["problems"][HIGH]["severity"] == "low"

    last = await _page(graph, KIND, PROBLEMS - 250, 500)
    assert (last["total"], len(last["problems"])) == (PROBLEMS, 250)

    past = await _page(graph, KIND, PROBLEMS + 10, 500)
    assert (past["total"], past["problems"]) == (PROBLEMS, [])


async def test_a_walk_through_every_page_sees_every_problem_once(graph: Neo4jRepository) -> None:
    await _plant(graph, PID, TIED_KIND, TIED, tied=True)

    seen: list[str] = []
    offset = 0
    while True:
        page = await _page(graph, TIED_KIND, offset, WALK_PAGE)
        assert page["total"] == TIED
        if not page["problems"]:
            break
        seen += [p["message"] for p in page["problems"]]
        offset += len(page["problems"])

    assert len(seen) == TIED, f"the walk read {len(seen)} rows for {TIED} problems"
    assert len(set(seen)) == TIED, f"{TIED - len(set(seen))} problems were read twice and as many never"


async def test_lines_written_as_text_are_ordered_as_numbers(graph: Neo4jRepository) -> None:
    """SonarQube's findings carry their line as TEXT; ordered as text, line 109 came before line 39
    on the live stand (2026-11-17). Red on `row.line` without `toInteger`."""
    await graph.query(
        "UNWIND $lines AS line "
        "CREATE (:Finding:Entity {project_id: $pid, fqn: $pid + '::finding/text-line/' + line, "
        "  rule_id: 'text_line', source: 'sonarqube', severity: 'low', message: 'at ' + line, "
        "  file_path: 'tests/one.py', line: line})",
        pid=PID, lines=["246", "39", "109"],
    )

    page = await _page(graph, "text_line", 0, 10)

    assert [p["line"] for p in page["problems"]] == [39, 109, 246]
