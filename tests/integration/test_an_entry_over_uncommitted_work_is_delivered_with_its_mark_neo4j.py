"""On a real Neo4j: an entry written over uncommitted work reaches its reader with that said beside it
(R-KR-55, KC-2.22).

The producer is `claim_delivery`, on both of its roads: `deliver` (the Read/Edit hook and the brief)
and `with_claims` (`get_knowledge` and `list_knowledge`). The state is the one the write recorded and
the sweep kept (`uncommitted.record_written_over`, `landed_work`), written here through those
functions rather than planted, so the delivery reads what the writer actually stores.

WHAT TURNS THESE RED: a waiting entry delivered with nothing beside it; the commit or the files
missing; an entry whose work landed, or written from a clean tree, still marked; an unread tree not
said; a road that does not attach it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import visibility
from graph_service.domain.claim_delivery import deliver, with_claims
from graph_service.domain.uncommitted import STATE_READ, STATE_UNKNOWN, TreeState, landed_work, record_written_over
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-55")]

PID = "p-uncommitted-delivery"
ROOTS = ("ai-council",)
NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo.query(
                "CREATE (:Entity:File {fqn: $f, project_id: $pid, path: 'ai-council/install.sh', "
                "name: 'install.sh', file_fingerprint: 'fp-1'})",
                f=f"{PID}::file/ai-council/install.sh", pid=PID,
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _entry(repo: Neo4jRepository, name: str, tree: TreeState | None) -> dict[str, Any]:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.query(
        "CREATE (k:Entity:KnowledgeEntry {fqn: $f, project_id: $pid, title: $n, type: 'note', content: 'b', "
        "content_hash: 'h'}) WITH k MATCH (f:File {fqn: $file}) MERGE (k)-[:DOCUMENTS]->(f)",
        f=fqn, pid=PID, n=name, file=f"{PID}::file/ai-council/install.sh",
    )
    if tree is not None:
        await record_written_over(repo, project_id=PID, entry_fqn=fqn, tree=tree, repo_roots=ROOTS, now=NOW)
    return {"fqn": fqn, "title": name}


def _over_the_script() -> TreeState:
    return TreeState(state=STATE_READ, head="0123456789abcdef", root="/w/checkout", dirty=("install.sh",))


async def _delivered(repo: Neo4jRepository, *entries: dict[str, Any]) -> dict[str, dict[str, Any]]:
    delivery = await deliver(repo, list(entries), project_id=PID, line=visibility.NO_LINE, apply_branch_scope=True)
    return {str(e["fqn"]): e for e in delivery.entries}


async def test_an_entry_waiting_for_its_work_says_so_with_the_commit_and_files(graph: Neo4jRepository) -> None:
    waiting = await _entry(graph, "waiting", _over_the_script())
    clean = await _entry(graph, "clean", TreeState(state=STATE_READ, head="0123456789abcdef", root="/w/checkout"))
    unread = await _entry(graph, "unread", TreeState(state=STATE_UNKNOWN))
    silent = await _entry(graph, "silent", None)

    got = await _delivered(graph, waiting, clean, unread, silent)

    assert got[waiting["fqn"]]["uncommitted"] == {
        "state": "waiting", "over": "0123456789abcdef", "files": ["ai-council/install.sh"],
        "written_at": "2026-10-08",
    }
    assert "uncommitted" not in got[clean["fqn"]], "a clean tree is not news"
    assert got[unread["fqn"]]["uncommitted"] == {"state": "unknown", "written_at": "2026-10-08"}
    assert "uncommitted" not in got[silent["fqn"]], "no reading was reported: nothing is said"


async def test_the_mark_goes_when_the_work_lands_and_turns_overdue_after_a_week(graph: Neo4jRepository) -> None:
    landing = await _entry(graph, "landing", _over_the_script())
    await landed_work(graph, project_id=PID, repo_roots=ROOTS, now=NOW + timedelta(days=8))
    assert (await _delivered(graph, landing))[landing["fqn"]]["uncommitted"]["state"] == "overdue"

    await graph.query("MATCH (f:File) SET f.file_fingerprint = 'fp-2'")
    await landed_work(graph, project_id=PID, repo_roots=ROOTS, now=NOW + timedelta(days=9))

    assert "uncommitted" not in (await _delivered(graph, landing))[landing["fqn"]]


async def test_the_reads_that_name_entries_carry_it_too(graph: Neo4jRepository) -> None:
    waiting = await _entry(graph, "waiting", _over_the_script())

    got = await with_claims(
        graph, [waiting], project_id=PID, line=visibility.NO_LINE, apply_branch_scope=True,
        keep_archived=True,
    )

    assert got[0]["uncommitted"]["state"] == "waiting"
