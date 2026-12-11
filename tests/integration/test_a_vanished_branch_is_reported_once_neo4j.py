"""A branch that left the clone is reported vanished on the pass that saw it go — not on every pass after.

The sweep read "vanished" as "known to the graph and not in the report", and a branch it had already
marked deleted is both, every hour, for ever. On the stand that re-marked 92–97 branches of keycloak
per pass (`knowledge/note/cc000db17b6742eeb073285171cbff1e`) and dropped the overlays of 1 200–1 850
branches an hour, all of them already empty (`knowledge/note/826da93187954dc8a2d53ca016e86646`).

A branch gone from the clone now carries ``gone = 'true'``; it is vanished once, and again only while its
overlay still holds nodes — a drop that failed is retried, one that succeeded is not repeated. A branch
that comes back is written (the mark cleared) and can vanish again.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlays import branch_overlay_id
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "55555555-5555-5555-5555-555555555555"
REPO = "66666666-6666-6666-6666-666666666666"
_MAIN = BranchSpec(name="main", tip_sha="m" * 40, is_default=True, is_base=True)
_FEAT = BranchSpec(name="feat/x", tip_sha="f" * 40, parent="main")


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _pass(repo: Neo4jRepository, *branches: BranchSpec) -> tuple[list[str], int]:
    stats = await sync_branches(repo, project_id=PID, repo_id=REPO, branches=list(branches))
    return list(stats.vanished), stats.marked_deleted


async def test_a_branch_is_vanished_once_and_again_only_while_its_overlay_holds_nodes(
    graph_repo: Neo4jRepository,
) -> None:
    await _pass(graph_repo, _MAIN, _FEAT)

    assert await _pass(graph_repo, _MAIN) == (["feat/x"], 1), "the pass that saw it go"
    assert await _pass(graph_repo, _MAIN) == ([], 0), "already gone, nothing left of it"

    # A drop that did not happen: the overlay still holds a node. The next pass offers it again.
    overlay = branch_overlay_id(PID, REPO, "feat/x")
    await graph_repo.batch_upsert("Class", [
        {"fqn": f"{overlay}::class/left", "properties": {"project_id": overlay}},
    ])
    assert await _pass(graph_repo, _MAIN) == (["feat/x"], 0), "a leftover overlay is offered again"

    await graph_repo.query("MATCH (n:Entity {project_id: $o}) DETACH DELETE n", o=overlay)
    assert await _pass(graph_repo, _MAIN) == ([], 0)


async def test_a_branch_that_comes_back_can_vanish_again(graph_repo: Neo4jRepository) -> None:
    await _pass(graph_repo, _MAIN, _FEAT)
    await _pass(graph_repo, _MAIN)

    vanished, _ = await _pass(graph_repo, _MAIN, _FEAT)
    assert vanished == []
    rows = await graph_repo.query("MATCH (b:Branch {name: 'feat/x'}) RETURN b.gone AS gone, b.status AS status")
    assert rows[0]["gone"] is None, "the branch is back; it is not gone"

    assert await _pass(graph_repo, _MAIN) == (["feat/x"], 1)


async def test_a_merged_branch_that_left_is_vanished_once_too(graph_repo: Neo4jRepository) -> None:
    """`MARK_DELETED` never turns merged into deleted, and so it never marked a merged branch at all:
    a merged branch that left the clone was offered again on every pass."""
    await _pass(graph_repo, _MAIN, _FEAT)
    await graph_repo.query(
        "MATCH (b:Branch {name: 'feat/x', repo_id: $r}) SET b.status = 'merged'", r=REPO,
    )

    vanished, _ = await _pass(graph_repo, _MAIN)
    assert vanished == ["feat/x"]
    assert await _pass(graph_repo, _MAIN) == ([], 0)
