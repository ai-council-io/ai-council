"""Audit one project's pending ticket projections. Pass --apply to repair matching rows.

Only distill_state on existing, identical tickets can change. Run between source sweeps.
Postgres uses PGHOST, PGPORT, PGUSER, PGPASSWORD and PGDATABASE. Set NEO4J_URI,
NEO4J_USER, NEO4J_PASSWORD and optionally NEO4J_DATABASE for the same installation.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections import Counter
from uuid import UUID

import asyncpg
from neo4j import AsyncGraphDatabase, AsyncSession, Query

_BATCH = 250
_RECORDS = """
SELECT r.graph_fqn AS fqn, s.provider AS provider, r.external_id AS number,
       r.fingerprint AS hash, coalesce(r.knowledge_fqn, '') AS note, r.distill_status AS state
FROM ticket_record r JOIN project_ticket_source s ON s.id = r.source_id
WHERE s.project_id::text = $1 AND r.distill_status IN ('distilled', 'stale')
  AND r.graph_fqn <> '' AND r.fingerprint <> ''
"""
_MATCH = """
UNWIND $rows AS row
MATCH (t:Entity:Ticket {fqn: row.fqn})
WHERE t.project_id = $project AND t.source_id = row.provider AND t.external_id = row.number
  AND t.distill_state = 'pending' AND row.state IN ['distilled', 'stale']
  AND t.content_hash = row.hash AND row.hash <> ''
  AND coalesce(t.knowledge_fqn, '') = row.note
"""


async def repair_batch(
    session: AsyncSession, project: str, rows: list[dict[str, str]], *, apply: bool,
) -> Counter[str]:
    change = "SET t.distill_state = row.state " if apply else ""
    query = Query(_MATCH + change + "RETURN row.state AS state, count(*) AS total", timeout=15)
    result = await session.run(query, project=project, rows=rows)
    return Counter({record["state"]: record["total"] async for record in result})


async def scan(
    pg: asyncpg.Connection, session: AsyncSession, project: str, *, apply: bool,
) -> tuple[int, Counter[str]]:
    totals: Counter[str] = Counter()
    scanned = 0
    async with pg.transaction(readonly=True):
        cursor = await pg.cursor(_RECORDS, project)
        while batch := await cursor.fetch(_BATCH):
            scanned += len(batch)
            totals.update(await repair_batch(session, project, [dict(r) for r in batch], apply=apply))
    return scanned, totals


async def reconcile(project: str, *, apply: bool) -> None:
    auth = (os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"])
    driver = AsyncGraphDatabase.driver(os.environ["NEO4J_URI"], auth=auth)
    async with driver, driver.session(database=os.getenv("NEO4J_DATABASE")) as session:
        pg = await asyncpg.connect(command_timeout=15)
        try:
            scanned, totals = await scan(pg, session, project, apply=apply)
        finally:
            await pg.close()
    print(project, "applied" if apply else "dry run", f"scanned={scanned}", dict(totals))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=UUID)
    parser.add_argument("--apply", action="store_true", help="Update the matched tickets in Neo4j")
    args = parser.parse_args()
    asyncio.run(reconcile(str(args.project), apply=args.apply))
