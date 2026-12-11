"""The Tickets page reaches every ticket of a source ten times keycloak's, on a real Neo4j (ADR-203).

What grows, from `tests/scale_profile.py`: the tickets of one project — `HEADROOM *
KEYCLOAK_ISSUES.tickets` (20 545 issues measured 2026-09-28, so 205 450 here). On the stand
(2026-10-12) keycloak held 4 126 of them; the page listed the newest 200 with a fixed `LIMIT`, searched
only those in the browser, and ticket #53368 — 235th from the top — could be neither scrolled to nor
found.

What must hold whatever the source's size:

* a ticket far below the newest page is found by its number, exact match first, and a number
  prefix finds the tickets whose number starts with it;
* any position of the ordered list is one call away (`offset`), and two adjacent pages neither
  repeat nor skip a ticket although whole runs of tickets share one `updated_on`;
* the total is the whole filter's; the status facet keeps every status of the base, in the base's
  order, counting what the search keeps — zero included, a chosen status too — and another
  project's tickets never enter any count (a control project carries the same numbers);
* text matches the subject and the assignee, case-insensitively.

WHAT TURNS IT RED: the fixed `LIMIT 200` without an offset, a search left to the browser, an order
without the fqn as its last key, a facet counted inside its own status choice.

WHAT IT DOES NOT HOLD: the cost of the label scan. Every statement starts from `MATCH (t:Ticket)`
narrowed by `project_id` — a scan of ONE label, which the plan gate admits (ADR-117: bounded by the
label, not the store). Measured here: see `CALL_BOUND_S` and the numbers in ADR-203.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.tickets import list_tickets
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, KEYCLOAK_ISSUES

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "aaaaaaaa-5333-4444-8555-666666666666"
#: Another project with the same numbers, subjects and statuses: none of it may leak in.
OTHER_PID = "bbbbbbbb-5333-4444-8555-666666666666"
TICKETS = HEADROOM * KEYCLOAK_ISSUES.tickets
OTHER_TICKETS = 2_000
PAGE = 100
#: Tickets sharing one `updated_on`: runs long enough that a page boundary falls inside one.
SAME_INSTANT_RUN = 250
#: The ticket the report could not reach, and how deep it sits here.
FAR_NUMBER = "53368"
#: The control population, known before the run.
ORGANIZATIONS = 13      # carry "Organizations Domain" in the subject
#: Seconds for one listing call (page, total and facet). Taken well inside on a development
#: machine; it bounds a regression in the plan, not the speed of the machine.
CALL_BOUND_S = 10.0

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="module")]


def _status(i: int) -> str | None:
    if i % 1_000 == 999:
        return None         # a ticket projected before statuses were read: counted, never a facet
    if i % 10 == 0:
        return "Closed"
    return "In Progress" if i % 10 in (1, 2) else "Open"


def _ticket(pid: str, i: int, base: datetime) -> dict[str, Any]:
    number = str(i + 1)
    subject = f"Ticket {number}"
    if 40_000 <= i < 40_000 + ORGANIZATIONS:
        subject = f"Organizations Domain broken {number}"
    return {
        "fqn": f"{pid}::ticket/github/{number}",
        "external_id": number,
        "subject": subject,
        "status": _status(i),
        "assignee": "Alice Smith" if i % 7 == 0 else "bob",
        # Whole runs share one instant, so only the fqn can order them.
        "updated_on": (base - timedelta(minutes=i // SAME_INSTANT_RUN)).isoformat(),
    }


#: The listing's order as the product defines it: newest first, the fqn breaking ties.
def _expected_order(rows: list[dict[str, Any]]) -> list[str]:
    by_fqn = sorted(rows, key=lambda r: r["fqn"])
    return [r["external_id"] for r in sorted(by_fqn, key=lambda r: r["updated_on"], reverse=True)]


BASE = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
ROWS = [_ticket(PID, i, BASE) for i in range(TICKETS)]
ORDER = _expected_order(ROWS)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        other = [_ticket(OTHER_PID, i, BASE) for i in range(OTHER_TICKETS)]
        for pid, rows in ((PID, ROWS), (OTHER_PID, other)):
            for start in range(0, len(rows), 5_000):
                await repo.query(
                    "UNWIND $rows AS row "
                    "CREATE (t:Ticket:Entity {fqn: row.fqn, project_id: $pid, source_id: 'github', "
                    "  external_id: row.external_id, subject: row.subject, assignee: row.assignee, "
                    "  updated_on: row.updated_on, created_on: row.updated_on}) "
                    "WITH t, row WHERE row.status IS NOT NULL SET t.status = row.status",
                    rows=rows[start:start + 5_000], pid=pid,
                )
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _timed(repo: Neo4jRepository, **kwargs: Any) -> dict[str, Any]:
    started = time.monotonic()
    out = await list_tickets(repo, PID, **kwargs)
    elapsed = time.monotonic() - started
    assert elapsed < CALL_BOUND_S, f"one listing call took {elapsed:.1f} s at {TICKETS} tickets"
    return out


def _numbers(out: dict[str, Any]) -> list[str]:
    return [t["external_id"] for t in out["tickets"]]


async def test_a_ticket_far_below_the_newest_page_is_found_by_its_number(
    graph: Neo4jRepository,
) -> None:
    depth = ORDER.index(FAR_NUMBER)
    assert depth > 200, "the control: the ticket sits below anything a fixed newest-200 shows"
    found = await _timed(graph, query=f"#{FAR_NUMBER}", limit=PAGE)
    for answer in (found, await _timed(graph, query=FAR_NUMBER, limit=PAGE)):
        assert _numbers(answer) == [FAR_NUMBER]
        assert answer["total"] == 1
    # A search that empties two statuses leaves their chips at zero rather than taking them away.
    assert {s["status"]: s["tickets"] for s in found["statuses"]} == {
        "Open": 1, "Closed": 0, "In Progress": 0,
    }

    prefix = await _timed(graph, query="5336", limit=PAGE)
    numbers = _numbers(prefix)
    assert numbers[0] == "5336", "the exact number leads"
    assert sorted(numbers) == sorted(["5336", *(f"5336{d}" for d in range(10))])
    assert prefix["total"] == 11


async def test_any_position_of_the_list_is_one_call_away(graph: Neo4jRepository) -> None:
    depth = ORDER.index(FAR_NUMBER)
    around = await _timed(graph, offset=depth - 1, limit=3)
    assert _numbers(around) == ORDER[depth - 1:depth + 2]
    assert around["total"] == TICKETS
    assert around["has_more"] is True

    last = await _timed(graph, offset=TICKETS - 2, limit=PAGE)
    assert _numbers(last) == ORDER[-2:]
    assert last["has_more"] is False


async def test_two_pages_neither_repeat_nor_skip_a_ticket(graph: Neo4jRepository) -> None:
    first = await _timed(graph, limit=PAGE)
    second = await _timed(graph, limit=PAGE, offset=PAGE)
    # The newest run of SAME_INSTANT_RUN tickets spans both pages: only the fqn orders it.
    assert _numbers(first) + _numbers(second) == ORDER[:2 * PAGE]


async def test_the_counts_are_the_whole_filter_s(graph: Neo4jRepository) -> None:
    expected: dict[str, int] = {}
    for i in range(TICKETS):
        status = _status(i)
        if status:
            expected[status] = expected.get(status, 0) + 1

    everything = await _timed(graph, limit=PAGE)
    assert everything["total"] == TICKETS, "another project's tickets entered the total"
    assert everything["base_total"] == TICKETS
    assert {s["status"]: s["tickets"] for s in everything["statuses"]} == expected

    closed = await _timed(graph, status="Closed", limit=PAGE)
    assert closed["total"] == expected["Closed"]
    assert {s["status"] for s in _numbers_statuses(closed)} == {"Closed"}
    assert {s["status"]: s["tickets"] for s in closed["statuses"]} == expected, (
        "a chosen status must not hide the others: the facet is counted without its own choice"
    )


def _numbers_statuses(out: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"status": t["status"]} for t in out["tickets"]]


async def test_text_reaches_the_subject_and_the_assignee(graph: Neo4jRepository) -> None:
    subject = await _timed(graph, query="organizations DOMAIN", limit=PAGE)
    assert subject["total"] == ORGANIZATIONS
    assert all("Organizations Domain" in t["subject"] for t in subject["tickets"])
    kept = [i for i in range(40_000, 40_000 + ORGANIZATIONS)]
    in_scope = {
        status: sum(1 for i in kept if _status(i) == status)
        for status in ("Open", "Closed", "In Progress")
    }
    assert {s["status"]: s["tickets"] for s in subject["statuses"]} == in_scope, (
        "every status of the base stays in the row, counted within the search"
    )
    assert subject["base_total"] == TICKETS

    assignee = await _timed(graph, query="alice", limit=PAGE)
    assert assignee["total"] == sum(1 for i in range(TICKETS) if i % 7 == 0)
    assert assignee["has_more"] is True
