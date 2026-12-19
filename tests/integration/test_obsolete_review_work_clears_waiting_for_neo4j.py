"""Closing review work and repairing old records remove their waiting marks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from graph_service import main
from graph_service.domain.claim_review_queue import CAUSE_ENTRY_GONE, lease_claim_reviews
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import (
    HEADROOM,
    OBSOLETE_REVIEW_PROBES_WITH_WAITING_MARK,
    OBSOLETE_REVIEW_REQUESTS_WITH_WAITING_MARK,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
PID = "obsolete-review-waiting-test"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncIterator[Neo4jRepository]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    try:
        yield repo
    finally:
        await repo.query("MATCH (r:ObsoleteWaitingTest) DELETE r")
        await repo.query("MATCH (s:KnowledgeReviewState {project_id: $pid}) DELETE s", pid=PID)
        await repo.close()


@pytest.mark.parametrize(("label", "probes"), [("ClaimReviewRequest", False), ("ClaimReviewProbe", True)])
async def test_closing_gone_work_clears_the_waiting_mark(graph: Neo4jRepository, label: str, probes: bool) -> None:
    at = datetime(2026, 12, 14, tzinfo=UTC)
    await graph.query(
        f"""
        CREATE (r:{label}:ObsoleteWaitingTest {{fqn: 'gone', project_id: $pid, entry_fqn: 'missing',
                 raised_at: $now, not_before: $now, status: 'pending', waiting_for: 'worker'}})
        """,
        pid=PID, now=at.isoformat(),
    )
    lease = await lease_claim_reviews(
        graph, project_id=PID, run_id="close-gone", probes=probes, limit=1, now=at, lease_for=timedelta(minutes=30),
    )
    assert lease.closed == 1 and not lease.items
    assert await graph.query("""
        MATCH (r:ObsoleteWaitingTest {fqn: 'gone'})
        RETURN r.status AS status, r.waiting_for AS waiting_for, r.cause AS cause
    """) == [{"status": "obsolete", "waiting_for": None, "cause": CAUSE_ENTRY_GONE}]


async def test_startup_repairs_old_marks_in_both_labels_at_scale(
    graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "_normalise_stored_tags", "_repair_call_markup", "_backfill_convention_audience",
        "_rekey_unaddressable_conventions", "_reconcile_convention_bindings", "_retire_curation_records",
    ):
        monkeypatch.setattr(main, name, AsyncMock())

    requests = HEADROOM * OBSOLETE_REVIEW_REQUESTS_WITH_WAITING_MARK
    probes = HEADROOM * OBSOLETE_REVIEW_PROBES_WITH_WAITING_MARK
    await graph.query("""
        UNWIND range(1, $requests) AS i
        CREATE (:ClaimReviewRequest:ObsoleteWaitingTest
                {status: 'obsolete', waiting_for: CASE WHEN i % 2 = 0 THEN 'worker' ELSE 'retry' END})
    """, requests=requests)
    await graph.query("""
        UNWIND range(1, $probes) AS i
        CREATE (:ClaimReviewProbe:ObsoleteWaitingTest
                {status: 'obsolete', waiting_for: CASE WHEN i % 2 = 0 THEN 'worker' ELSE 'retry' END})
    """, probes=probes)
    await graph.query("""
        CREATE (:ClaimReviewRequest:ObsoleteWaitingTest {status: 'pending', waiting_for: 'worker'}),
               (:ClaimReviewProbe:ObsoleteWaitingTest {status: 'pending', waiting_for: 'retry'}),
               (:ObsoleteWaitingTest {status: 'obsolete', waiting_for: 'other'})
    """)

    for _ in range(2):
        await main._repair_stored_records(graph)
        assert await graph.query("""
            MATCH (r:ObsoleteWaitingTest)
            RETURN r.status AS status, r.waiting_for AS mark, count(r) AS n ORDER BY status, mark
        """) == [
            {"status": "obsolete", "mark": "other", "n": 1},
            {"status": "obsolete", "mark": None, "n": requests + probes},
            {"status": "pending", "mark": "retry", "n": 1},
            {"status": "pending", "mark": "worker", "n": 1},
        ]
