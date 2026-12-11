"""End-to-end pipeline test: analysis + graph storage."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_plugins.runner import run_analysis
from graph_service.domain import project_purge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PYTHON_PROJECT = Path(__file__).parent.parent / "reference" / "projects" / "python_clean_arch"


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
    yield
    event_loop.run_until_complete(
        graph_repo.query("MATCH (n) DETACH DELETE n"),
    )


@pytest.mark.integration
class TestPipelineE2E:
    def test_full_analysis_python_project(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Run full L1-L10 analysis on a Python reference project and store in Neo4j."""
        # Step 1: Run analysis
        results = run_analysis(PYTHON_PROJECT, "bookshop", ["python"])
        assert "L1_structure" in results
        assert "L3_metrics" in results
        assert "data_layer" in results

        # Step 2: Collect all nodes and edges from all layers
        all_nodes = []
        all_edges = []
        for _layer_name, layer_result in results.items():
            if layer_result and layer_result.nodes:
                all_nodes.extend(layer_result.nodes)
            if layer_result and layer_result.edges:
                all_edges.extend(layer_result.edges)

        assert len(all_nodes) > 0
        assert len(all_edges) > 0

        # Step 3: Store nodes in Neo4j
        for node in all_nodes:
            props = dict(node.properties) if node.properties else {}
            props["project_id"] = "bookshop"
            event_loop.run_until_complete(
                graph_repo.upsert_node(
                    label=node.label,
                    fqn=node.fqn,
                    properties=props,
                ),
            )

        # Step 4: Store edges in Neo4j
        stored_edges = 0
        for edge in all_edges:
            result = event_loop.run_until_complete(
                graph_repo.create_edge(
                    source_fqn=edge.source_fqn,
                    target_fqn=edge.target_fqn,
                    rel_type=edge.edge_type,
                    properties=edge.properties or {},
                ),
            )
            if result is not None:
                stored_edges += 1

        assert stored_edges > 0

        # Step 5: Verify graph contains expected data
        # Multiple layers may produce nodes with the same FQN (e.g. L3 and L6 both
        # augment Class nodes). Neo4j MERGE deduplicates them, so unique count < total.
        unique_fqns = {n.fqn for n in all_nodes}
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n) RETURN count(n) AS cnt"),
        )
        assert records[0]["cnt"] == len(unique_fqns)

        # Verify we can query specific node types
        modules = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:PythonModule) RETURN count(n) AS cnt"),
        )
        assert modules[0]["cnt"] >= 5

        tables = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:Table) RETURN count(n) AS cnt"),
        )
        assert tables[0]["cnt"] == 3

        # Verify edges exist in graph
        edge_records = event_loop.run_until_complete(
            graph_repo.query("MATCH ()-[r]->() RETURN count(r) AS cnt"),
        )
        assert edge_records[0]["cnt"] > 0

    def test_analysis_results_are_consistent(self) -> None:
        """Verify that analysis pipeline produces consistent results across runs."""
        results1 = run_analysis(PYTHON_PROJECT, "bookshop", ["python"])
        results2 = run_analysis(PYTHON_PROJECT, "bookshop", ["python"])

        for layer_name in results1:
            r1 = results1[layer_name]
            r2 = results2[layer_name]
            if r1 is None:
                assert r2 is None
                continue
            assert len(r1.nodes) == len(r2.nodes), f"Node count mismatch in {layer_name}"
            assert len(r1.edges) == len(r2.edges), f"Edge count mismatch in {layer_name}"

    def test_cleanup_project_data(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A project's data can be removed from the graph completely — in the purge's batches.

        One call cannot finish a large project inside any deadline, so the repository refuses a
        project's base id and the purge workflow drains `purge_batch` instead (ADR-180). Both
        halves are asserted: the refusal deletes nothing, and the batches leave nothing behind.
        """
        for i in range(5):
            event_loop.run_until_complete(
                graph_repo.upsert_node(
                    "Module",
                    f"proj1::mod/{i}",
                    {"name": str(i), "project_id": "proj1"},
                ),
            )

        with pytest.raises(ValueError, match="PurgeProjectDataBatch"):
            event_loop.run_until_complete(graph_repo.delete_project_data("proj1"))
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n) RETURN count(n) AS cnt"),
        )
        assert records[0]["cnt"] == 5, "a refused teardown must not have deleted anything"

        async def drain() -> int:
            deleted = 0
            for _ in range(100):
                batch = await project_purge.purge_batch(graph_repo, "proj1", "all", batch_size=2)
                deleted += batch.deleted
                if batch.done:
                    return deleted
            pytest.fail("the purge of proj1 never reported done")

        assert event_loop.run_until_complete(drain()) == 5
        records = event_loop.run_until_complete(
            graph_repo.query("MATCH (n) RETURN count(n) AS cnt"),
        )
        assert records[0]["cnt"] == 0
