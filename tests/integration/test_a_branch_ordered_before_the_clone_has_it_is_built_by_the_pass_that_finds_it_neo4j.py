"""An order for a branch the graph knows only by name reaches the pass that finds it in the clone.

The branch is put in the graph the way a knowledge write puts it there before anybody pushed it
(`anchors._create_unseen_branch`: no tip, ``observed = 'false'``). The unit files say which
statements run; only a real Neo4j can say that the three of them agree:

* the order is placed on the line, not refused (`order_overlay`);
* a pass whose clone still lacks the branch neither builds it nor deletes it, and leaves the
  order standing (`sync_branches`, `stale_overlays`);
* the pass that finds the branch marks it seen before it plans, and then takes it as work,
  while a branch found in the same pass with no order stays dormant.

Measured 2026-11-16 on the stand: `fix/single-defect` was written on at 08:49Z, pushed at
09:24Z, after the 09:00Z pass. Its review was refused as "never pushed — push it", with nothing
to press, and the next pass would have brought it in dormant.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.anchors import BranchAnchor, _create_unseen_branch
from graph_service.domain.branches import (
    BranchSpec,
    branch_fqn,
    order_overlay,
    stale_overlays,
    sync_branches,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
#: Outside any activity window, so only an order can make a found line work.
_OLD = "2025-01-01T00:00:00Z"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository on the shared container, clean keyspace per test (async: see the
    neighbouring sweep file for why a sync fixture tears down on the wrong loop)."""
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _branch(repo: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (b:Branch {fqn: $fqn}) RETURN b", fqn=branch_fqn(PID, REPO, name),
    )
    return dict(rows[0]["b"]) if rows else {}


_MAIN = BranchSpec(name="main", tip_sha="m" * 40, is_default=True, is_base=True)


def _pushed(name: str, tip: str) -> BranchSpec:
    return BranchSpec(name=name, tip_sha=tip * 40, tip_committed_at=_OLD, parent="main")


async def _taken(repo: Neo4jRepository) -> list[str]:
    report = await stale_overlays(repo, PID, repo_id=REPO, active_days=30)
    return [str(entry["name"]) for entry in report.entries]


@pytest.mark.asyncio
async def test_the_pass_that_finds_the_branch_in_the_clone_builds_it(graph_repo: Neo4jRepository) -> None:
    await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=[_MAIN])
    assert await _create_unseen_branch(graph_repo, PID, BranchAnchor(repo_id=REPO, branch="fix/x"))
    assert (await _branch(graph_repo, "fix/x")).get("observed") == "false", "not the shape a knowledge write leaves"

    order = await order_overlay(graph_repo, project_id=PID, repo_id=REPO, name="fix/x")
    assert order.placed, order
    assert await _taken(graph_repo) == []

    # A pass whose clone still lacks the branch: nothing built, nothing deleted, the order stands.
    await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=[_MAIN])
    blind = await _branch(graph_repo, "fix/x")
    assert blind.get("status") == "active", "a branch the clone never had is not a deleted one"
    assert blind.get("overlay_demanded_at"), "a pass that did not find the branch dropped its order"
    assert await _taken(graph_repo) == []

    # The pass that finds it, and another branch pushed with it that nobody asked about.
    await sync_branches(
        graph_repo, project_id=PID, repo_id=REPO,
        branches=[_MAIN, _pushed("fix/x", "a"), _pushed("fix/y", "b")],
    )
    found = await _branch(graph_repo, "fix/x")
    assert found.get("observed") == "true"
    assert found.get("overlay_demanded_at"), "the sweep that found the branch dropped its order"
    assert await _taken(graph_repo) == ["fix/x"], "the control fix/y must stay out: only the order brings a line in"
