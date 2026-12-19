"""A reconciliation cannot complete a changed ticket or put a missing one back."""

from __future__ import annotations

from itertools import islice
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from neo4j import AsyncGraphDatabase

from scripts.repair_ticket_distill_state import repair_batch, scan
from tests.scale_profile import HEADROOM, KEYCLOAK_ISSUES

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_the_repair_bounds_both_reads_and_writes_at_ten_times_the_largest_source() -> None:
    volume = KEYCLOAK_ISSUES.tickets * HEADROOM
    records = ({"number": str(i), "hash": "a" * 64, "note": f"p::knowledge/note/{i}"} for i in range(volume))
    cursor = MagicMock()
    cursor.fetch = AsyncMock(side_effect=lambda size: list(islice(records, size)))
    pg = MagicMock()
    pg.cursor = AsyncMock(return_value=cursor)
    with patch("scripts.repair_ticket_distill_state.repair_batch", return_value={}) as write:
        scanned, _ = await scan(pg, MagicMock(), "p", apply=True)
    assert scanned == volume
    assert max(call.args[0] for call in cursor.fetch.await_args_list) <= 250
    assert max(len(call.args[2]) for call in write.await_args_list) <= 250
    assert [int(r["number"]) for call in write.await_args_list for r in call.args[2]] == list(range(volume))


async def test_only_the_same_pending_projections_are_repaired_once(neo4j_container: Neo4jContainer) -> None:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    rows = [
        dict(fqn=f"p::ticket/github/{n}", number=str(n), provider="github", hash="v1",
             state="stale" if n == 1 else "distilled", note="" if n == 1 else "note")
        for n in range(10)
    ]
    async with driver, driver.session() as session:
        await session.run("MATCH (n) DETACH DELETE n")
        await session.run(
            "UNWIND $rows AS row CREATE (t:Ticket:Entity {fqn:row.fqn, source_id:row.provider, "
            "project_id:'p', external_id:row.number, content_hash:'v1', distill_state:'pending'}) "
            "SET t.knowledge_fqn = CASE WHEN row.note <> '' THEN row.note END", rows=rows[:-1],
        )
        rows[2]["hash"] = "v2"
        rows[3]["note"] = "different"
        rows[4]["provider"] = "other"
        rows[5]["number"] = "different"
        rows[6]["state"] = "pending"
        await session.run("MATCH (t:Ticket {external_id:'7'}) SET t.distill_state='stale'")
        await session.run("MATCH (t:Ticket {external_id:'8'}) SET t.project_id='other'")
        assert await repair_batch(session, "other-project", rows, apply=True) == {}
        expected = {"distilled": 1, "stale": 1}
        assert await repair_batch(session, "p", rows, apply=False) == expected
        assert await repair_batch(session, "p", rows, apply=True) == expected
        assert await repair_batch(session, "p", rows, apply=True) == {}
        result = await session.run("MATCH (t:Ticket) RETURN t.distill_state AS state ORDER BY t.external_id")
        assert [r["state"] async for r in result] == ["distilled", "stale", *(["pending"] * 5), "stale", "pending"]
        await session.run("MATCH (n) DETACH DELETE n")
