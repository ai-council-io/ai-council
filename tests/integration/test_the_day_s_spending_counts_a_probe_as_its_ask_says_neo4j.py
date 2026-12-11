"""On a real Neo4j: which calibration probes the day's spending counts — the table of cases, for the condition
`SPENT_CYPHER` carries over a probe.

The condition is written without a disjunction because of how Neo4j plans one beside an index seek
(knowledge/note/9bdce8a557d84e7abda3ef48fe905b4c, section 17); the plan is held by the plan gate
(`test_a_sweep_statement_seeks_whatever_the_statistics_say_neo4j.py`). What this holds is the answer, against the
statement as it stood before KR-62 (`SPENT_THAT_TIED`): a probe taken today is the day's unless a person asked for its
measurement before the take — taken after the ask, it is outside the budget; taken before the ask, or at its very
moment, it was the day's.

WHAT TURNS THESE RED: a probe taken after the ask counted (`ELSE true`); a probe nobody asked for left out (a CASE
with no ELSE, `requested_at` read as if NULL were a value); the ask compared the other way round.

Not seen here: the requests' half of the count and the day's window over many rows — the plan gate's world holds both.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.claim_review_queue import PROBE_LABEL, SPENT_CYPHER
from graph_service.domain.claim_reviews import REQUEST_LABEL
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.integration.test_a_sweep_statement_seeks_whatever_the_statistics_say_neo4j import SPENT_THAT_TIED

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration]

DAY = "2026-11-10T00:00:00+00:00"
TAKEN = "2026-11-10T08:00:00+00:00"
#: One project per case, its one probe taken at `TAKEN` (or the day before) and asked for at the moment named.
CASES: dict[str, tuple[str, str | None, int]] = {
    # project: (taken_at, requested_at, probes the day's spending counts)
    "p-never-asked": (TAKEN, None, 1),
    "p-asked-before-the-take": (TAKEN, "2026-11-10T07:00:00+00:00", 0),
    "p-asked-at-the-take": (TAKEN, TAKEN, 1),
    "p-asked-after-the-take": (TAKEN, "2026-11-10T09:00:00+00:00", 1),
    "p-taken-the-day-before": ("2026-11-09T08:00:00+00:00", None, 0),
}


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        async with repo.write_transaction(PROBE_LABEL, REQUEST_LABEL) as tx:
            await tx.query(
                f"UNWIND $rows AS row CREATE (p:{PROBE_LABEL}:Entity:BaseEntity) SET p = row",
                rows=[
                    {"fqn": f"{pid}::claim-review-probe/0", "project_id": pid, "status": "answered",
                     "taken_at": taken_at, "requested_at": requested_at}
                    for pid, (taken_at, requested_at, _) in CASES.items()
                ],
            )
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _probes_today(repo: Neo4jRepository, statement: str) -> dict[str, Any]:
    rows = await repo.query(statement, pids=list(CASES), day=DAY)
    assert sorted(row["project_id"] for row in rows) == sorted(CASES), rows
    assert all(row["spent"] == row["probes_today"] for row in rows), f"the world holds no requests: {rows}"
    return {row["project_id"]: row["probes_today"] for row in rows}


async def test_the_day_s_spending_counts_each_probe_as_its_ask_says(graph: Neo4jRepository) -> None:
    counted = await _probes_today(graph, SPENT_CYPHER)
    assert counted == {pid: want for pid, (_, _, want) in CASES.items()}


async def test_the_day_s_spending_answers_as_it_did_before_its_condition_lost_the_disjunction(
    graph: Neo4jRepository,
) -> None:
    assert await _probes_today(graph, SPENT_CYPHER) == await _probes_today(graph, SPENT_THAT_TIED)
