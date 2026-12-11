"""The hourly branch sweep's RPC never runs a statement that reads the whole store.

`SyncBranches` runs for every repository of every project every hour, and its cost multiplies: it
drops the overlay of every branch that vanished, and on the stand it dropped 1 200-1 850 overlays an
hour (2026-12-03). Each drop ended in `project-purge:unlabelled` — `MATCH (n) WHERE NOT n:Entity`,
a read of all 8.7 million nodes — and the hundreds of reads in a row took Neo4j's heap down
(`knowledge/note/826da93187954dc8a2d53ca016e86646`). A statement that is right once per project purge is
wrong once per vanished branch, and no plan gate saw it: `test_no_lookup_by_project_scans_the_graph`
judges reads narrowed to a project, and this one names none.

So the road itself is driven: the real servicer on a real Neo4j, a repository whose branches vanish
with their overlays (one of them deleted on an earlier pass, as the sweep re-reports it every hour),
and every statement the RPC sends profiled (`tests.neo4j_work.WorkCountingRepository`). Not one plan
may read the whole store (`tests.neo4j_work.store_wide_operators`).

What it does NOT see: statements sent around the repository through a bare driver, `CALL … IN
TRANSACTIONS` (PROFILE cannot run it; nothing on this road sends one), and the sweep's other steps —
the orchestrator's git work and the overlay rebuilds, which run elsewhere.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import BranchSpec, SyncBranchesRequest
from ai_council_shared.overlays import branch_overlay_id
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import WorkCountingRepository

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "33333333-3333-3333-3333-333333333333"
REPO = "44444444-4444-4444-4444-444444444444"
_MAIN = BranchSpec(name="main", tip_sha="m" * 40, is_default=True, is_base=True)


def _branch(name: str, tip: str) -> BranchSpec:
    return BranchSpec(name=name, tip_sha=tip * 40, parent="main", parent_inferred=True)


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _sweep(servicer: GraphServiceImpl, *branches: BranchSpec) -> None:
    await servicer.sync_branches(
        SyncBranchesRequest(project_id=PID, repo_id=REPO, branches=list(branches)),
    )


async def _overlay(repo: WorkCountingRepository, branch: str) -> str:
    """Nodes in the branch's overlay, written through the product's write path."""
    overlay = branch_overlay_id(PID, REPO, branch)
    await repo.batch_upsert("Class", [
        {"fqn": f"{overlay}::class/{i}", "properties": {"project_id": overlay, "file_path": f"app/c{i}.py"}}
        for i in range(3)
    ])
    return overlay


async def _left(repo: WorkCountingRepository, overlay: str) -> int:
    rows = await repo.query("MATCH (n:Entity {project_id: $o}) RETURN count(n) AS c", o=overlay)
    return int(rows[0]["c"])


async def test_the_hourly_sweep_reads_no_store_wide_plan(graph: WorkCountingRepository) -> None:
    servicer = GraphServiceImpl(repository=graph)
    await _sweep(servicer, _MAIN, _branch("feat/gone-before", "a"), _branch("feat/a", "b"), _branch("feat/b", "c"))
    # A branch that vanished on an earlier pass: each later pass asks whether its overlay still holds a
    # node (`branches:overlays-still-held`), so that statement is in the counted pass too.
    await _sweep(servicer, _MAIN, _branch("feat/a", "b"), _branch("feat/b", "c"))
    dropped = [await _overlay(graph, "feat/a"), await _overlay(graph, "feat/b")]
    assert [await _left(graph, o) for o in dropped] == [3, 3], "the seed is not what this test reasons about"

    async with graph.counting(PID) as work:
        await _sweep(servicer, _MAIN)

    assert [await _left(graph, o) for o in dropped] == [0, 0], "the control: the pass dropped the overlays"
    assert any(name.startswith("project-purge:") for name in work.by_statement), (
        f"the control: the drop ran through the purge — {sorted(work.by_statement)}"
    )
    assert not work.store_wide, "\n".join(
        f"{name}\n    " + "\n    ".join(operators) for name, operators in sorted(work.store_wide.items())
    )
