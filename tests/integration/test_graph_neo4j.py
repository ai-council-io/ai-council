"""Integration tests for graph-service with real Neo4j."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from graph_service.domain import graph_view
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    """Create Neo4jRepository backed by a real Neo4j container."""
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))

    repo = Neo4jRepository(driver=driver)

    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo

    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_neo4j(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    """Clean up all nodes after each test."""
    yield
    event_loop.run_until_complete(
        graph_repo.query("MATCH (n) DETACH DELETE n"),
    )


@pytest.mark.integration
class TestGraphServiceNeo4j:
    def test_upsert_and_query_node(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        result = event_loop.run_until_complete(
            graph_repo.upsert_node(
                label="Module",
                fqn="test::module/main",
                properties={"name": "main", "project_id": "test"},
            ),
        )
        assert result is not None
        assert result["fqn"] == "test::module/main"
        assert result["name"] == "main"

        # Query it back
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:Module {fqn: $fqn}) RETURN n", fqn="test::module/main"),
        )
        assert len(records) == 1

    def test_upsert_idempotent(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        for _ in range(3):
            event_loop.run_until_complete(
                graph_repo.upsert_node(
                    label="Class",
                    fqn="test::class/Foo",
                    properties={"name": "Foo", "project_id": "test"},
                ),
            )
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:Class) RETURN count(n) AS cnt"),
        )
        assert records[0]["cnt"] == 1

    def test_create_edge(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(
            graph_repo.upsert_node("Module", "test::mod/a", {"name": "a", "project_id": "test"}),
        )
        event_loop.run_until_complete(
            graph_repo.upsert_node("Module", "test::mod/b", {"name": "b", "project_id": "test"}),
        )
        edge = event_loop.run_until_complete(
            graph_repo.create_edge(
                source_fqn="test::mod/a",
                target_fqn="test::mod/b",
                rel_type="DEPENDS_ON",
                properties={"weight": 3},
            ),
        )
        assert edge is not None

        # Verify via query
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (a)-[r:DEPENDS_ON]->(b) RETURN r.weight AS w"),
        )
        assert len(records) == 1
        assert records[0]["w"] == 3

    def test_batch_upsert(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        nodes = [
            {"fqn": f"test::func/f{i}", "properties": {"name": f"f{i}", "project_id": "test"}}
            for i in range(10)
        ]
        count = event_loop.run_until_complete(
            graph_repo.batch_upsert(label="Function", nodes=nodes),
        )
        assert count == 10

        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:Function) RETURN count(n) AS cnt"),
        )
        assert records[0]["cnt"] == 10

    def test_ego_graph_returns_identified_nodes_and_edges(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The neighbourhood of one entity, against a real database (AF-98).

        Replaces `test_traverse`, which asserted `len(paths) >= 1` against
        `repo.traverse` and never looked inside a row. It could not fail: the
        rows carried a single `path` key, the caller read `row["fqn"]` off them,
        and every node in the product's ego graph came back with an empty id and
        no edges for as long as the branch existed. The assertions below are the
        ones that would have caught it.
        """
        for fqn in ["test::mod/a", "test::mod/b", "test::mod/c"]:
            event_loop.run_until_complete(
                graph_repo.upsert_node("Module", fqn, {"name": fqn.split("/")[1], "project_id": "test"}),
            )
        event_loop.run_until_complete(
            graph_repo.create_edge("test::mod/a", "test::mod/b", "DEPENDS_ON"),
        )
        event_loop.run_until_complete(
            graph_repo.create_edge("test::mod/b", "test::mod/c", "DEPENDS_ON"),
        )

        graph = event_loop.run_until_complete(
            graph_view.get_project_graph(
                graph_repo, "test", level="package", depth=3,
                start_fqn="test::mod/a", include_tests=True,
            ),
        )
        fqns = {node["fqn"] for node in graph["nodes"]}
        assert fqns == {"test::mod/a", "test::mod/b", "test::mod/c"}
        assert all(node["id"] and node["label"] for node in graph["nodes"])
        pairs = {(e["source"], e["target"]) for e in graph["edges"]}
        assert pairs == {
            ("test::mod/a", "test::mod/b"),
            ("test::mod/b", "test::mod/c"),
        }

    def test_ego_graph_of_an_isolated_entity_is_that_entity(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """"Nothing depends on this" must not render as "this does not exist"."""
        event_loop.run_until_complete(
            graph_repo.upsert_node(
                "Module", "test::mod/lonely",
                {"name": "lonely", "project_id": "test"},
            ),
        )
        graph = event_loop.run_until_complete(
            graph_view.get_project_graph(
                graph_repo, "test", level="package", depth=2,
                start_fqn="test::mod/lonely", include_tests=True,
            ),
        )
        assert [n["fqn"] for n in graph["nodes"]] == ["test::mod/lonely"]
        assert graph["edges"] == []

    def test_delete_project_data(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # The RPC tears down ONE overlay scope (ADR-180); a project's own data goes through the
        # purge workflow's batches, covered by test_project_purge_neo4j.py.
        overlay = "proj1::overlay/task/t1"
        for i in range(5):
            event_loop.run_until_complete(
                graph_repo.upsert_node("Module", f"{overlay}::mod/{i}", {"name": str(i), "project_id": overlay}),
            )
        event_loop.run_until_complete(
            graph_repo.upsert_node("Module", "proj1::mod/x", {"name": "x", "project_id": "proj1"}),
        )

        deleted = event_loop.run_until_complete(
            graph_repo.delete_project_data(overlay),
        )
        assert deleted == 5

        # The project's base scope is not the overlay's to take.
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n) RETURN count(n) AS cnt"),
        )
        assert records[0]["cnt"] == 1

    def test_check_connectivity(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        result = event_loop.run_until_complete(graph_repo.check_connectivity())
        assert result is True
