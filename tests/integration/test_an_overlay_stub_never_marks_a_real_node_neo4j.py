"""On a real Neo4j: an overlay recompute never marks a real node as a stub, either way round (KR-17).

An overlay is rewritten by its `rescan` set only, and for the unchanged end of an edge it keeps it
writes a stub. Until KR-17 the stub was a MERGE onto whatever node stood under its fqn, so a real
node an earlier pass wrote took ``overlay_stub = 'true'`` — and every reader of the line dropped it
as a husk: `claims.symbols_on_line` answered the symbol as gone, and the sweep raised a review of a
position whose code had not moved (`borrowed_code_differs`, 41 such tasks without a diff on two
release lines in three days, KR-17 «Probe 2026-10-23»). The other order kept the mark too: a real
row over an earlier stub sets its properties and removes no key it is not handed.

Every hop is the product's: the analysis's `overlay_difference`, `rebase_node` and `overlay_row`,
the batch document, the servicer's `BatchUpsert`, the store — and the reader is `symbols_on_line`,
the one the sweep reads a line's code with. The control is the old row shape (`node_row`, a MERGE),
which must still leave the mark and the symbol unread; without it a store that drops every stub
would pass this file.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_shared.graph_batch import NodeRow, batch_upsert_requests
from analysis_worker.storage import (
    OVERLAY_STUB_PROPERTY,
    edge_row,
    node_row,
    overlay_difference,
    overlay_row,
    rebase_edge,
    rebase_node,
)
from graph_service.domain.claims import symbols_on_line
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "p-stub"
OVERLAY = f"{PID}::overlay/branch/r/release"
FA = "python_function/repo.a.fa"
FB = "python_function/repo.b.fb"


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


def _tree(fa_print: str) -> tuple[list[NodeData], list[EdgeData]]:
    """Two files, a function in each, and `fb` calling `fa` — as the analysis describes a tree."""
    nodes = [
        NodeData(fqn=f"{PID}::file/a.py", label="File", properties={"path": "a.py", "name": "a.py"}),
        NodeData(fqn=f"{PID}::file/b.py", label="File", properties={"path": "b.py", "name": "b.py"}),
        NodeData(fqn=f"{PID}::{FA}", label="Function",
                 properties={"name": "fa", "file_path": "a.py", "ast_fingerprint": fa_print}),
        NodeData(fqn=f"{PID}::{FB}", label="Function",
                 properties={"name": "fb", "file_path": "b.py", "ast_fingerprint": "fb1"}),
    ]
    edges = [
        EdgeData(source_fqn=f"{PID}::file/a.py", target_fqn=f"{PID}::{FA}", edge_type="DEFINES"),
        EdgeData(source_fqn=f"{PID}::file/b.py", target_fqn=f"{PID}::{FB}", edge_type="DEFINES"),
        EdgeData(source_fqn=f"{PID}::{FB}", target_fqn=f"{PID}::{FA}", edge_type="CALLS"),
    ]
    return nodes, edges


async def _send(repo: Neo4jRepository, nodes: list[NodeRow], edges: list[object] = ()) -> None:  # type: ignore[assignment]
    servicer = GraphServiceImpl(repository=repo)
    for request in batch_upsert_requests(nodes=nodes, edges=edges):  # type: ignore[arg-type]
        await servicer.batch_upsert(request)


async def _base(repo: Neo4jRepository) -> None:
    nodes, edges = _tree("fa-base")
    await _send(repo, [node_row(n, PID) for n in nodes], [edge_row(e) for e in edges])


async def _overlay_pass(
    repo: Neo4jRepository, changed: set[str], *, row: Callable[[NodeData, str], NodeRow] = overlay_row,
) -> None:
    """One recompute of the branch's overlay, rescanning ``changed`` — the branch's `fa` differs."""
    nodes, edges = overlay_difference(*_tree("fa-branch"), changed)
    moved = [rebase_node(n, PID, OVERLAY) for n in nodes]
    await _send(repo, [row(n, OVERLAY) for n in moved], [edge_row(rebase_edge(e, PID, OVERLAY)) for e in edges])


async def _overlay_fa(repo: Neo4jRepository) -> dict[str, object]:
    (row,) = await repo.query(
        "MATCH (n:Function {fqn: $fqn}) RETURN n.overlay_stub AS stub, n.ast_fingerprint AS print",
        fqn=f"{OVERLAY}::{FA}",
    )
    return dict(row)


async def _read_on_the_line(repo: Neo4jRepository) -> dict[str, str | None]:
    symbols = await symbols_on_line(
        repo, project_id=PID, repo_id="r", branch="release", identities=[FA, FB], layers=[PID, OVERLAY],
    )
    return {identity: symbol.fingerprint for identity, symbol in symbols.items()}


async def test_a_stub_written_after_the_real_node_leaves_it_real(graph_repo: Neo4jRepository) -> None:
    await _base(graph_repo)
    await _overlay_pass(graph_repo, {"a.py", "b.py"})

    await _overlay_pass(graph_repo, {"b.py"})

    assert await _overlay_fa(graph_repo) == {"stub": None, "print": "fa-branch"}
    assert await _read_on_the_line(graph_repo) == {FA: "fa-branch", FB: "fb1"}


async def test_a_real_node_written_after_its_stub_clears_the_mark(graph_repo: Neo4jRepository) -> None:
    await _base(graph_repo)
    await _overlay_pass(graph_repo, {"b.py"})
    assert (await _overlay_fa(graph_repo))["stub"] == "true", "control: the stub is still created"

    await _overlay_pass(graph_repo, {"a.py"})

    assert await _overlay_fa(graph_repo) == {"stub": None, "print": "fa-branch"}
    assert await _read_on_the_line(graph_repo) == {FA: "fa-branch", FB: "fb1"}


async def test_the_edge_to_a_stub_still_lands(graph_repo: Neo4jRepository) -> None:
    """A stub exists so the edge writer's MATCH-both-ends finds an end; create-only must keep that."""
    await _base(graph_repo)

    await _overlay_pass(graph_repo, {"b.py"})

    rows = await graph_repo.query(
        "MATCH (:Function {fqn: $src})-[r:CALLS]->(:Function {fqn: $dst}) RETURN count(r) AS n",
        src=f"{OVERLAY}::{FB}", dst=f"{OVERLAY}::{FA}",
    )
    assert rows[0]["n"] == 1


async def test_control_the_old_row_marks_the_real_node_and_the_line_loses_it(graph_repo: Neo4jRepository) -> None:
    await _base(graph_repo)
    await _overlay_pass(graph_repo, {"a.py", "b.py"}, row=node_row)

    await _overlay_pass(graph_repo, {"b.py"}, row=node_row)

    assert await _overlay_fa(graph_repo) == {"stub": "true", "print": "fa-branch"}
    assert FA not in await _read_on_the_line(graph_repo), (
        "the defect itself: a real node with the mark reads as gone on the line"
    )
    assert OVERLAY_STUB_PROPERTY == "overlay_stub"
