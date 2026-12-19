"""A hot refresh computes across files, but only changed graph data needs to be written."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_shared.analysis_contract import LayeredAnalysisInput
from analysis_worker import core, storage
from analysis_worker.hot import run_hot_analysis
from analysis_worker.layer_delta import reuse_unchanged_rows
from neo4j import AsyncGraphDatabase
from temporalio.testing import ActivityEnvironment

from tests.graph_service_process import GraphServiceProcess

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration
PID = "b9c9b9b7-272a-44c9-965e-660eee809ddb"


async def _refresh(root: Path, job: str) -> tuple[int, int]:
    with patch.object(storage, "upsert_rows", wraps=storage.upsert_rows) as writes:
        result = await ActivityEnvironment().run(run_hot_analysis, LayeredAnalysisInput(
            project_path=str(root), project_id=PID, languages=["python"], job_id=job, vectorize=False,
        ))
    assert not result["errors"], result["errors"]
    assert "L3_metrics" in result["layers_completed"]
    nodes = [n for c in writes.call_args_list for n in c.kwargs.get("nodes", []) if n.label != "LayerMetadata"]
    edges = [e for c in writes.call_args_list for e in c.kwargs.get("edges", [])]
    assert (result["stats"]["nodes"], result["stats"]["edges"]) == (len(nodes), len(edges))
    return len(nodes), len(edges)


async def test_one_file_edit_does_not_rewrite_the_project(
    neo4j_container: Neo4jContainer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for i in range(32):
        (tmp_path / f"part{i}.py").write_text(f"def fn{i}():\n    return {i}\n")
    uri = neo4j_container.get_connection_url()
    monkeypatch.setattr(core, "_register_native_source_best_effort", AsyncMock())
    monkeypatch.setattr(core, "_update_layer_progress", AsyncMock())
    with GraphServiceProcess(neo4j_url=uri) as graph:
        monkeypatch.setattr(core.settings, "graph_service_host", graph.address)
        initial = await _refresh(tmp_path, "initial")
        assert initial[0] >= 96 and initial[1] >= 64
        assert await _refresh(tmp_path, "unchanged") == (0, 0)
        (tmp_path / "part0.py").write_text("def fn0():\n    if True:\n        return 3\n")
        nodes, edges = await _refresh(tmp_path, "body")
        assert 0 < nodes < 8 and edges == 0
        (tmp_path / "part0.py").write_text("def renamed():\n    return 3\n")
        nodes, edges = await _refresh(tmp_path, "rename")
        assert 0 < nodes < 8 and 0 < edges < 5
        async with AsyncGraphDatabase.driver(uri, auth=("neo4j", "password")) as driver:
            rows = await driver.execute_query(
                "MATCH (:Entity)-[:DEFINES]->(f:Function {project_id:$pid}) RETURN DISTINCT f.name AS name",
                pid=PID,
            )
            assert {r["name"] for r in rows.records} == {"renamed", *(f"fn{i}" for i in range(1, 32))}
            await driver.execute_query("MATCH (f:Function {project_id:$pid, name:'fn1'}) DETACH DELETE f", pid=PID)
            healed = await _refresh(tmp_path, "missing")
            assert 0 < healed[0] < 5 and 0 < healed[1] < 5
            assert await _refresh(tmp_path, "repaired") == (0, 0)


async def test_hot_after_full_checks_values_and_explicit_removals(
    neo4j_container: Neo4jContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = "1b524238-9af7-4af7-8fab-7256759a1d9e"
    nodes = [NodeData(fqn=f"{pid}::function/{i}", label="Function", properties={"name": str(i)}) for i in range(2)]
    edge = EdgeData(source_fqn=nodes[0].fqn, target_fqn=nodes[1].fqn, edge_type="CALLS", properties={"line": 2})

    async def store() -> tuple[int, int]:
        return await storage._store_graph(pid, nodes, [edge], "L3_metrics")

    uri = neo4j_container.get_connection_url()
    with GraphServiceProcess(neo4j_url=uri) as graph:
        monkeypatch.setattr(core.settings, "graph_service_host", graph.address)
        assert await store() == (2, 1)
        with reuse_unchanged_rows():
            assert await store() == (0, 0)
            nodes[0].properties["name"] = None
            edge.properties["line"] = 4
            assert await store() == (1, 1)
            assert await store() == (0, 0)
        async with AsyncGraphDatabase.driver(uri, auth=("neo4j", "password")) as driver:
            result = await driver.execute_query(
                "MATCH (a:Function {project_id:$pid})-[r:CALLS]->(b) RETURN a.name, r.line, b.name", pid=pid,
            )
            assert [tuple(row) for row in result.records] == [(None, "4", "1")]
