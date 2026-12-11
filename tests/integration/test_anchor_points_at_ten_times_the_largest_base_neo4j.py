"""Settling anchor points at ten times the largest knowledge base stored (ADR-233, BR-D1; R-KR-42), against a
real Neo4j.

What grows: the anchors of one repository's lines that have no point yet — at worst every anchor of the
base, on the first sweep after the release. The worst case is ten times the largest stored base
(`KNOWLEDGE_ENTRIES_STORED_LARGEST`), every entry anchored on the default branch, in the four shapes the
pass decides between: from before the release, no reading, a clean tree, work not committed.

A pass is two statements whatever the backlog, and it settles everything it can name in that one pass: a
second pass finds nothing new to write.

WHAT TURNS THESE RED: statements per pass growing with the backlog; an anchor its rule can name left
for a later pass; the pass slower than its bound at ten times the base.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.anchor_points import (
    NO_READING_GRACE,
    UNPLACED_LIMIT,
    AnchorPlacement,
    place_anchors,
    settle_anchor_points,
    unplaced_work,
)
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRIES_STORED_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]

PID = "77777777-6666-6666-6666-777777777777"
REPO = "88888888-6666-6666-6666-888888888888"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_STORED_LARGEST
#: One pass on the stand's hardware is well under this; ten times over it is a regression.
PASS_BOUND_S = 60
STATEMENTS_PER_PASS = 2
_DIRTY = '{"ai-council/x.py": {"was": "a", "work": "b"}}'


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


class _Counting:
    """The repository, counting the statements a pass sends."""

    def __init__(self, repo: Neo4jRepository) -> None:
        self._repo = repo
        self.statements = 0

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.statements += 1
        return await self._repo.query(cypher, **params)

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        return getattr(self._repo, name)


async def _base(repo: Neo4jRepository, written_at: str) -> None:
    for tip in ("m1", "m2"):
        await sync_branches(
            repo, project_id=PID, repo_id=REPO, branches=[BranchSpec(name="main", tip_sha=tip, is_default=True)],
        )
    await repo.query(
        """
        UNWIND range(0, $n - 1) AS i
        MATCH (b:Branch {fqn: $main})
        CREATE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/note/v' + toString(i), project_id: $pid,
                                         title: 'v' + toString(i), type: 'note', content: 'body', content_hash: 'h'})
        WITH k, b, i % 4 AS shape
        SET k.uncommitted_state = CASE shape WHEN 2 THEN 'read' WHEN 3 THEN 'read' END,
            k.uncommitted_over = CASE shape WHEN 2 THEN 'm1' WHEN 3 THEN 'm1' END,
            k.uncommitted_files = CASE shape WHEN 2 THEN '{}' WHEN 3 THEN $dirty END
        CREATE (k)-[a:ANCHORED_IN {commit_sha: 'm2', anchor_state: 'anchored', task_id: '', incarnation: '1'}]->(b)
        SET a.written_seq = CASE WHEN shape = 0 THEN null ELSE 1 END,
            a.written_at = CASE WHEN shape = 0 THEN null ELSE $written_at END
        """,
        n=ENTRIES, main=branch_fqn(PID, REPO, "main"), pid=PID, dirty=_DIRTY, written_at=written_at,
    )


async def _points(repo: Neo4jRepository) -> dict[Any, int]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {project_id: $pid})-[a:ANCHORED_IN]->() RETURN a.point_seq AS seq, count(*) AS n",
        pid=PID,
    )
    return {row["seq"]: int(row["n"]) for row in rows}


async def test_one_pass_settles_ten_times_the_largest_base_in_two_statements(graph: Neo4jRepository) -> None:
    now = datetime.now(UTC)
    await _base(graph, (now - NO_READING_GRACE - timedelta(minutes=1)).isoformat())
    counting = _Counting(graph)

    started = time.monotonic()
    first = await settle_anchor_points(counting, project_id=PID, repo_id=REPO, now=now)  # type: ignore[arg-type]
    elapsed = time.monotonic() - started

    quarter = ENTRIES // 4
    assert counting.statements == STATEMENTS_PER_PASS
    assert elapsed < PASS_BOUND_S, f"one pass over {ENTRIES} anchors took {elapsed:.1f} s"
    assert first.migrated == quarter + (ENTRIES % 4 > 0)
    assert await _points(graph) == {0: first.migrated, 1: first.settled, None: ENTRIES - first.migrated - first.settled}
    assert first.settled == ENTRIES - first.migrated - quarter, "every anchor its rule can name, in one pass"

    second = await settle_anchor_points(counting, project_id=PID, repo_id=REPO, now=now)  # type: ignore[arg-type]

    assert (second.migrated, second.settled) == (0, 0)
    assert counting.statements == 2 * STATEMENTS_PER_PASS


async def test_what_only_git_can_place_is_listed_and_placed_in_one_statement_each(graph: Neo4jRepository) -> None:
    """BR-3.1c: every clean-tree anchor of ten times the base over a HEAD the journal does not name — the worst
    listing there is. One statement lists at most `UNPLACED_LIMIT`, newest first; one statement places them."""
    await _base(graph, datetime.now(UTC).isoformat())
    await graph.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid}) SET k.uncommitted_state = 'read', k.uncommitted_over = 'x9', "
        "k.uncommitted_files = '{}'",
        pid=PID,
    )
    counting = _Counting(graph)

    started = time.monotonic()
    lines = await unplaced_work(counting, project_id=PID, repo_id=REPO)  # type: ignore[arg-type]
    entries = tuple(entry for line in lines for work in line.works for entry in work.entries)
    placed = await place_anchors(
        counting, project_id=PID, repo_id=REPO,  # type: ignore[arg-type]
        placements=[AnchorPlacement(branch="main", over="x9", seq=2, sha="m2", entries=entries)],
    )
    elapsed = time.monotonic() - started

    assert counting.statements == 2
    assert len(entries) == UNPLACED_LIMIT < ENTRIES, "the listing is bounded however much waits"
    assert placed == UNPLACED_LIMIT
    assert elapsed < PASS_BOUND_S, f"listing and placing over {ENTRIES} anchors took {elapsed:.1f} s"
