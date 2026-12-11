"""An order placed before the graph has a merge-request line reaches the pass that brings it in.

The unit file (``test_a_merge_request_line_can_be_ordered_before_it_is_read.py``) says which
statements run and in which transaction; it cannot execute them. What only a real Neo4j can say:

* the kept-aside order lands on the line the branch pass writes, as the line's demand, and is gone;
* the pass's own planning then takes that line as work instead of counting it dormant — the whole
  point: one pass brings a fresh pull request in AND builds it;
* an order no pass met in its lifetime is dropped, and a fresh one is kept;
* a line that already carries a LATER demand keeps it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import (
    OVERLAY_DEMAND_TTL,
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
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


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


def _instant(delta: timedelta = timedelta(0)) -> str:
    return (datetime.now(UTC) + delta).strftime(_FORMAT)


async def _branch(repo: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (b:Branch {fqn: $fqn}) RETURN b", fqn=branch_fqn(PID, REPO, name),
    )
    return dict(rows[0]["b"]) if rows else {}


async def _orders(repo: Neo4jRepository) -> list[str]:
    rows = await repo.query(
        "MATCH (d:OverlayDemand {project_id: $pid}) RETURN d.name AS name ORDER BY name", pid=PID,
    )
    return [str(row["name"]) for row in rows]


_MAIN = BranchSpec(name="main", tip_sha="m" * 40, is_default=True, is_base=True)


def _line(number: int) -> BranchSpec:
    return BranchSpec(
        name=f"pull/{number}", tip_sha=f"{number:040d}", parent="main", merge_request=number,
    )


@pytest.mark.asyncio
async def test_the_pass_that_brings_the_line_in_builds_it(graph_repo: Neo4jRepository) -> None:
    order = await order_overlay(graph_repo, project_id=PID, repo_id=REPO, name="pull/7")
    assert order.placed, order
    assert await _orders(graph_repo) == ["pull/7"]

    await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=[_MAIN, _line(7), _line(8)])

    assert (await _branch(graph_repo, "pull/7")).get("overlay_demanded_at"), "the order did not land"
    assert not (await _branch(graph_repo, "pull/8")).get("overlay_demanded_at"), (
        "the control: a line nobody ordered must not carry a demand"
    )
    assert await _orders(graph_repo) == [], "an applied order must not stay behind"

    report = await stale_overlays(graph_repo, PID, repo_id=REPO, active_days=30)
    assert [entry["name"] for entry in report.entries] == ["pull/7"]
    assert report.dormant == 1, "pull/8, nobody's order, stays dormant"


@pytest.mark.asyncio
async def test_an_order_no_pass_met_in_its_lifetime_is_dropped(graph_repo: Neo4jRepository) -> None:
    await order_overlay(
        graph_repo, project_id=PID, repo_id=REPO, name="pull/5",
        at=_instant(-OVERLAY_DEMAND_TTL - timedelta(hours=1)),
    )
    await order_overlay(graph_repo, project_id=PID, repo_id=REPO, name="pull/6")

    await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=[_MAIN])

    assert await _orders(graph_repo) == ["pull/6"]


@pytest.mark.asyncio
async def test_a_line_that_was_asked_about_later_keeps_the_later_demand(
    graph_repo: Neo4jRepository,
) -> None:
    await order_overlay(
        graph_repo, project_id=PID, repo_id=REPO, name="pull/9", at=_instant(-timedelta(hours=2)),
    )
    later = _instant()
    await graph_repo.query(
        "MERGE (b:Branch {fqn: $fqn}) SET b.project_id = $pid, b.repo_id = $repo, "
        "b.name = 'pull/9', b.overlay_demanded_at = $later, b:Entity",
        fqn=branch_fqn(PID, REPO, "pull/9"), pid=PID, repo=REPO, later=later,
    )

    await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=[_MAIN, _line(9)])

    assert (await _branch(graph_repo, "pull/9"))["overlay_demanded_at"] == later
    assert await _orders(graph_repo) == []


@pytest.mark.asyncio
async def test_an_ordinary_branch_the_graph_does_not_have_is_still_refused(
    graph_repo: Neo4jRepository,
) -> None:
    order = await order_overlay(graph_repo, project_id=PID, repo_id=REPO, name="feat/typo")

    assert not order.placed
    assert await _orders(graph_repo) == []
