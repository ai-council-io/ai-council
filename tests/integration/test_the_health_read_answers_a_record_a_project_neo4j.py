"""The health read's rows arrive as one record a project, and unfold into the requests' rows (KR-45, part A).

What it does not see: the time a read takes — the reason for the form (the async driver pays about 0.1 ms for each
record of an answer, `knowledge/note/c86fb0ca62ef43039efd65f9e0aa9fe2`) is measured on the stand, not here; the
order of a project's rows, which no reader depends on; and any statement of the health read but
`claim-review-queue:health`.

`claim-review-queue:health` answers what waits and what ended inside the window. Answered one record a request, it
cost the stand 340 ms of the 0.43 s panel 07 and `/metrics` wait for (2 758 records, 2026-11-12), while the server
answered in 25–35 ms. It now answers one record a project, its rows collected, and the read unfolds them before
`review_health` sees them — which must therefore see what it saw before: every row of the world, no other.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import claim_review_queue
from graph_service.domain.claim_review_queue import HEALTH_ROWS_CYPHER, HEALTH_WINDOW, knowledge_review_health
from graph_service.domain.claim_reviews import (
    REQUEST_ANSWERED,
    REQUEST_COULD_NOT_REVIEW,
    REQUEST_FAILED,
    REQUEST_LABEL,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    REQUEST_REFUSED,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-42")]

PROJECTS = tuple(f"aaaaaaaa-4545-4545-4545-00000000000{i}" for i in range(1, 4))
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
INSIDE = NOW - HEALTH_WINDOW / 2
OUTSIDE = NOW - HEALTH_WINDOW - timedelta(days=1)
#: The keys of a row as `review_health` reads it.
ROW_KEYS = ("project_id", "status", "event_at", "raised_at", "ended_at", "waiting_for", "cause", "cause_at", "task")


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def _requests(pid: str, n: int) -> list[dict[str, Any]]:
    """One project's requests, every status the read tells apart, inside and outside its window — the ``n``-th
    project's own count of each, so the projects' rows differ in number too. Each as its writer leaves it."""
    at = _iso(INSIDE)
    rows: list[dict[str, Any]] = []

    def add(status: str, **props: Any) -> None:  # noqa: ANN401 — node properties are of any type
        i = len(rows)
        rows.append({
            "fqn": f"{pid}::claim-review/{i}", "project_id": pid, "status": status,
            "raised_at": _iso(INSIDE - timedelta(hours=i + 1)), "event_at": _iso(INSIDE - timedelta(hours=i + 2)),
            "task": "code" if i % 2 else "pair", **props,
        })

    for _ in range(n):
        add(REQUEST_PENDING)
    add(REQUEST_PENDING, waiting_for="worker", cause="no agent-job-worker took it", cause_at=at, task=None)
    add(REQUEST_LEASED, taken_at=at)
    for _ in range(n):
        add(REQUEST_ANSWERED, answered_at=at, cause="")
    add(REQUEST_ANSWERED, answered_at=_iso(OUTSIDE), cause="")
    add(REQUEST_REFUSED, closed_at=at, cause="the entry is not the reviewer's to judge")
    add(REQUEST_COULD_NOT_REVIEW, closed_at=at, cause="the entry is too big to send")
    add(REQUEST_COULD_NOT_REVIEW, closed_at=_iso(OUTSIDE), cause="long ago")
    add(REQUEST_FAILED, cause_at=at, cause="the reviewer did not answer")
    add(REQUEST_FAILED, cause_at=_iso(OUTSIDE), cause="long ago")
    add(REQUEST_OBSOLETE, obsoleted_at=at, cause="")
    return rows


WORLD = [row for n, pid in enumerate(PROJECTS, start=1) for row in _requests(pid, n)]


def _expected(row: dict[str, Any]) -> dict[str, Any] | None:
    """The row the read answers for a request of the world, or None — from the request as written."""
    since = _iso(NOW - HEALTH_WINDOW)
    status = row["status"]
    if status in (REQUEST_PENDING, REQUEST_LEASED):
        ended = None
    elif status == REQUEST_OBSOLETE:
        return None
    else:
        ended = row.get({REQUEST_ANSWERED: "answered_at", REQUEST_FAILED: "cause_at"}.get(status, "closed_at"))
        if ended is None or ended < since:
            return None
    return {**{key: row.get(key) for key in ROW_KEYS}, "ended_at": ended}


EXPECTED = [expected for row in WORLD if (expected := _expected(row)) is not None]


@pytest_asyncio.fixture
async def repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver: AsyncDriver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repository = Neo4jRepository(driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repository.query(f"MATCH (r:{REQUEST_LABEL}) DETACH DELETE r")
        async with repository.write_transaction(REQUEST_LABEL) as tx:
            await tx.query(
                f"UNWIND $rows AS row CREATE (r:{REQUEST_LABEL}:Entity:BaseEntity) SET r = row", rows=WORLD,
            )
        try:
            yield repository
        finally:
            await repository.query(f"MATCH (r:{REQUEST_LABEL}) DETACH DELETE r")
            await driver.close()


class _Asked(Neo4jRepository):
    """Answers nothing and keeps what the health read asked `claim-review-queue:health` with — the read's own
    parameters, so this test cannot ask the statement for something the product never does."""

    def __init__(self) -> None:
        super().__init__(driver=None)
        self.params: dict[str, Any] | None = None

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
        if cypher == HEALTH_ROWS_CYPHER:
            self.params = params
        return []


async def _asked_params() -> dict[str, Any]:
    asked = _Asked()
    await knowledge_review_health(asked, now=NOW)
    assert asked.params is not None, "the health read no longer asks claim-review-queue:health"
    return asked.params


def _sorted(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: repr(sorted(row.items())))


async def test_the_statement_answers_one_record_a_project(repo: Neo4jRepository) -> None:
    assert len(EXPECTED) > 2 * len(PROJECTS), "the world must hold more rows than projects for this to judge"

    records = await repo.query(HEALTH_ROWS_CYPHER, **await _asked_params())

    projects = [record["project_id"] for record in records]
    assert len(records) <= len(PROJECTS) and len(set(projects)) == len(projects), (
        f"{len(records)} records for {len(PROJECTS)} projects and {len(EXPECTED)} rows: the statement answers "
        "a record a request, and the driver pays for each"
    )


async def test_the_read_hands_on_every_row_of_the_world_and_no_other(repo: Neo4jRepository) -> None:
    seen: list[list[dict[str, Any]]] = []
    real = claim_review_queue.review_health

    def recording(rows: list[dict[str, Any]], *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — passed through
        seen.append([dict(row) for row in rows])
        return real(rows, *args, **kwargs)

    with patch.object(claim_review_queue, "review_health", side_effect=recording):
        healths = await knowledge_review_health(repo, now=NOW)

    [rows] = seen
    assert _sorted(rows) == _sorted(EXPECTED)
    assert {health.project_id for health in healths} >= set(PROJECTS)
