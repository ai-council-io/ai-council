"""Persist real plugin output through the analysis layer store and read it from Neo4j."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_plugins.runner import run_analysis_collected
from analysis_worker import storage
from neo4j import AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess

if TYPE_CHECKING:
    from pathlib import Path

    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PYTHON_PID = "f42ef0e0-0000-4000-8000-000000000001"
PRISMA_PID = "f42ef0e0-0000-4000-8000-000000000002"


async def _store(root: Path, project_id: str, *layers: str) -> None:
    results = await run_analysis_collected(root, project_id)
    for layer in layers:
        result = results[layer]
        await storage._store_graph(project_id, result.nodes, result.edges, layer_key=layer)


async def _relationships(driver: AsyncDriver, project_id: str) -> list[tuple[str, str, str]]:
    result = await driver.execute_query(
        "MATCH (source:Entity {project_id: $pid})-[r:USES_TECHNOLOGY|EXPOSES|MAPS_TO]->(target:Entity) "
        "RETURN source.fqn AS source, type(r) AS kind, target.fqn AS target ORDER BY source, kind, target",
        pid=project_id,
    )
    return [(row["source"], row["kind"], row["target"]) for row in result.records]


async def test_project_and_distinct_python_handlers_survive_the_layer_store(
    neo4j_container: Neo4jContainer, tmp_path: Path,
) -> None:
    (tmp_path / "requirements.txt").write_text("fastapi\n")
    app = tmp_path / "app.py"
    app.write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        "def factory():\n"
        "    @app.get('/nested')\n"
        "    def echo():\n        return 1\n"
        "def other():\n"
        "    @app.get('/nested')\n"
        "    def echo():\n        return 2\n"
        "class API:\n"
        "    @app.get('/method')\n"
        "    def echo(self):\n        return 3\n",
    )
    uri = neo4j_container.get_connection_url()
    async with AsyncGraphDatabase.driver(uri, auth=("neo4j", "password")) as driver:
        with GraphServiceProcess(neo4j_url=uri) as graph, patch.object(
            storage.settings, "graph_service_host", graph.address,
        ):
            await _store(tmp_path, PYTHON_PID, "L0_stack", "L0_filesystem", "L3_metrics")
            first = await _relationships(driver, PYTHON_PID)
            (tmp_path / "requirements.txt").write_text("")
            app.write_text("def factory():\n    return None\n")
            await _store(tmp_path, PYTHON_PID, "L0_stack", "L0_filesystem", "L3_metrics")
            assert await _relationships(driver, PYTHON_PID) == []

    assert first == [
        (f"{PYTHON_PID}::project/{PYTHON_PID}", "USES_TECHNOLOGY",
         f"{PYTHON_PID}::technology/backend_framework/fastapi"),
        (f"{PYTHON_PID}::python_function/app.API.echo", "EXPOSES", f"{PYTHON_PID}::endpoint/app.GET_method"),
        (f"{PYTHON_PID}::python_function/app.factory.<locals>.echo", "EXPOSES",
         f"{PYTHON_PID}::endpoint/app.GET_nested"),
        (f"{PYTHON_PID}::python_function/app.other.<locals>.echo", "EXPOSES",
         f"{PYTHON_PID}::endpoint/app.GET_nested"),
    ]


async def test_prisma_models_are_distinct_and_swept_when_the_layer_becomes_empty(
    neo4j_container: Neo4jContainer, tmp_path: Path,
) -> None:
    (tmp_path / "app.ts").write_text("export const value = 1;\n")
    schemas = [tmp_path / name / "schema.prisma" for name in ("billing", "catalog")]
    for schema in schemas:
        schema.parent.mkdir()
        schema.write_text("model Account {\n  id Int @id\n}\n")
    uri = neo4j_container.get_connection_url()
    async with AsyncGraphDatabase.driver(uri, auth=("neo4j", "password")) as driver:
        with GraphServiceProcess(neo4j_url=uri) as graph, patch.object(
            storage.settings, "graph_service_host", graph.address,
        ):
            await _store(tmp_path, PRISMA_PID, "data_layer")
            first = await _relationships(driver, PRISMA_PID)
            for schema in schemas:
                schema.write_text("")
            await _store(tmp_path, PRISMA_PID, "data_layer")
            assert await _relationships(driver, PRISMA_PID) == []
            models = await driver.execute_query(
                "MATCH (m:PrismaModel {project_id: $pid}) RETURN count(m) AS n", pid=PRISMA_PID,
            )
            assert models.records[0]["n"] == 0

    assert len({source for source, _, _ in first}) == 2
    assert {(kind, target) for _, kind, target in first} == {("MAPS_TO", f"{PRISMA_PID}::table/account")}
