"""The landing pass at ten times the largest knowledge base measured (R-KR-55, R-KR-42), against a
real Neo4j.

What grows: the entries waiting for their uncommitted work — at worst every entry of the base, each
waiting for a file. The worst case is taken from `tests/scale_profile.py`: ten times the largest base
(`KNOWLEDGE_ENTRIES_LARGEST_BASE`), every entry waiting, one file each.

A pass looks at `LANDING_ENTRIES_PER_PASS` entries, the ones looked at longest ago first, in a bounded
number of statements whatever the backlog. Seen red: before the rotation the pass read the OLDEST
waiting entries every time, so a backlog whose first page never landed starved every entry behind it
— `test_a_backlog_is_walked_in_turn` failed with 2 000 entries looked at and none past the first page
ever landing.

WHAT TURNS THESE RED: statements per pass growing with the backlog; a page read again before the rest
were looked at; a landed entry not lifted within one full walk.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.uncommitted import LANDING_ENTRIES_PER_PASS, landed_work
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRIES_LARGEST_BASE

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]

PID = "77777777-5555-5555-5555-777777777777"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)
#: One pass on the stand's hardware is well under this; ten times over it is a regression.
PASS_BOUND_S = 30
#: What a pass may issue on one line whatever its page: the page, the line's layers, the path
#: resolution (spellings, then the suffix fallback), the fingerprints, the write.
STATEMENTS_PER_PASS = 8


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
            await repo._ensure_label_index("File")  # noqa: SLF001
            for start in range(0, ENTRIES, 5_000):
                await repo.query(
                    "UNWIND range($start, $end - 1) AS i "
                    "CREATE (f:Entity:File {fqn: $pid + '::file/ai-council/f' + toString(i) + '.py', n: i, "
                    "  project_id: $pid, path: 'ai-council/f' + toString(i) + '.py', file_fingerprint: 'fp'}) "
                    "CREATE (k:Entity:KnowledgeEntry {"
                    "  fqn: $pid + '::knowledge/note/' + right('0000' + toString(i), 5), "
                    "  project_id: $pid, type: 'note', content_hash: 'h', uncommitted_state: 'read', "
                    "  uncommitted_over: 'abc', uncommitted_line: '', uncommitted_at: $at, "
                    "  uncommitted_files: '{\"ai-council/f' + toString(i) + '.py\": "
                    "    {\"was\": \"fp\", \"work\": null}}'}) "
                    "CREATE (k)-[:DOCUMENTS]->(f)",
                    start=start, end=min(start + 5_000, ENTRIES), pid=PID, at=NOW.isoformat(),
                )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _pass(repo: Neo4jRepository, at: datetime) -> tuple[int, int, int, float]:
    statements: list[str] = []
    asked = repo.query

    async def counted(cypher: str, **params: object) -> list[dict[str, object]]:
        statements.append(cypher)
        return await asked(cypher, **params)

    repo.query = counted  # type: ignore[method-assign]
    started = time.monotonic()
    try:
        report = await asyncio.wait_for(landed_work(repo, project_id=PID, now=at), timeout=PASS_BOUND_S)
    finally:
        repo.query = asked  # type: ignore[method-assign]
    return report.looked, report.landed, len(statements), time.monotonic() - started


async def test_a_pass_is_one_page_in_a_bounded_number_of_statements(graph: Neo4jRepository) -> None:
    looked, landed, statements, took = await _pass(graph, NOW + timedelta(hours=1))
    print(f"\nentries {ENTRIES}: a pass looked at {looked} in {statements} statement(s), {took:.2f} s")  # noqa: T201

    assert looked == LANDING_ENTRIES_PER_PASS and landed == 0
    assert statements <= STATEMENTS_PER_PASS, "statements grow with the page, not with the backlog"


async def test_a_backlog_is_walked_in_turn(graph: Neo4jRepository) -> None:
    """Every file moves except the first page's: within one full walk every entry behind the first
    page lands, and the first page — never moving — is looked at again only after them."""
    await graph.query(
        "MATCH (f:File {project_id: $pid}) WHERE f.n >= $page "
        "SET f.file_fingerprint = 'moved'",
        pid=PID, page=LANDING_ENTRIES_PER_PASS,
    )
    walk = math.ceil(ENTRIES / LANDING_ENTRIES_PER_PASS)
    landed_total = 0
    for n in range(walk):
        _, landed, statements, _ = await _pass(graph, NOW + timedelta(hours=1, minutes=n))
        landed_total += landed
        assert statements <= STATEMENTS_PER_PASS

    assert landed_total == ENTRIES - LANDING_ENTRIES_PER_PASS, (
        f"{landed_total} of {ENTRIES - LANDING_ENTRIES_PER_PASS} moved entries landed in {walk} passes: the "
        "pass reads the same page again instead of walking the backlog"
    )
