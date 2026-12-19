"""Exercise directed dependency paths against Neo4j's shortest-path planner."""

from __future__ import annotations

import pytest
from graph_service.domain.paths import find_path
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    graph_repo,  # noqa: F401 — imported fixture
)

_PROJECT = "path-regression"


def _package(name: str) -> str:
    return f"{_PROJECT}::python_package/repo.{name}"


async def _seed(repo: Neo4jRepository, edges: list[tuple[str, str]]) -> None:
    await repo.query(
        """
        UNWIND $edges AS edge
        MERGE (a:Entity:PythonPackage {project_id: $pid, fqn: edge[0]})
        MERGE (b:Entity:PythonPackage {project_id: $pid, fqn: edge[1]})
        FOREACH (_ IN CASE WHEN a.fqn STARTS WITH $tests THEN [1] ELSE [] END |
            SET a.is_test = 'true')
        FOREACH (_ IN CASE WHEN b.fqn STARTS WITH $tests THEN [1] ELSE [] END |
            SET b.is_test = 'true')
        MERGE (a)-[:DEPENDS_ON]->(b)
        """,
        pid=_PROJECT, tests=_package("tests."),
        edges=[[_package(source), _package(target)] for source, target in edges],
    )


@pytest.mark.parametrize("consumer", ["consumer", "tests.contracts"])
async def test_a_shared_consumer_cannot_connect_its_dependencies(
    graph_repo: Neo4jRepository, consumer: str,  # noqa: F811
) -> None:
    await _seed(graph_repo, [(consumer, "rag"), (consumer, "orchestrator")])
    result = await find_path(graph_repo, _PROJECT, _package("rag"), _package("orchestrator"))
    assert result["found"] is False

    direct = await find_path(graph_repo, _PROJECT, _package(consumer), _package("orchestrator"))
    assert direct["length"] == 1


async def test_shortest_path_skips_a_shorter_route_through_tests(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo, [
        ("rag", "tests.contracts"), ("tests.contracts", "orchestrator"),
        ("rag", "client"), ("client", "transport"), ("transport", "orchestrator"),
    ])
    source, target = _package("rag"), _package("orchestrator")
    too_short = await find_path(
        graph_repo, _PROJECT, source, target, rels=["DEPENDS_ON"], max_depth=2,
    )
    assert too_short["found"] is False

    result = await find_path(graph_repo, _PROJECT, source, target, rels=["DEPENDS_ON"])
    assert [node["fqn"] for node in result["nodes"]] == [
        _package(name) for name in ("rag", "client", "transport", "orchestrator")
    ]
