"""On a real Neo4j: a project's convention scores are weighted by what each language measured.

Written through the real servicer (so `None` travels as absence and removes the property) and read
through the real `get_quality_scores`, which runs `CONVENTIONS_CYPHER`. The known answer:

    Java root        type_hint_coverage 1.0 over 800 functions
    TypeScript root  type_hint_coverage 0.5 over 200 functions
    JavaScript root  not measured — the score written as None, count 0
    legacy package   0.0 with no count — written before the counts existed

    weighted     (1.0 * 800 + 0.5 * 200) / 1000 = 0.9
    unweighted   mean(1.0, 0.5, 0.0)             = 0.5   <- the old query, legacy included
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import AffectedScope, AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l6_conventions.common import ConventionPlugin
from ai_council_plugins.runner import run_analysis
from ai_council_shared.graph_batch import batch_upsert_requests
from analysis_worker import convention_rollup, storage
from analysis_worker.storage import node_row
from graph_service.domain.quality import get_quality_scores
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, LARGEST_PACKAGE_GRAPH

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

_PID = "p"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _write(repo: Neo4jRepository, *packages: NodeData) -> None:
    servicer = GraphServiceImpl(repository=repo)
    for request in batch_upsert_requests(nodes=[node_row(p, _PID) for p in packages]):
        await servicer.batch_upsert(request)


def _package(fqn: str, label: str, **properties: object) -> NodeData:
    return NodeData(fqn=f"{_PID}::{fqn}", label=label, properties=properties)


@pytest.fixture
def worker_graph(graph_repo: Neo4jRepository) -> Iterator[None]:
    servicer = GraphServiceImpl(repository=graph_repo)
    with (
        patch.object(storage, "create_stub", return_value=(servicer, None)),
        patch.object(storage, "close_channel_safely"),
        patch.object(convention_rollup, "create_stub", return_value=(servicer, None)),
        patch.object(convention_rollup, "close_channel_safely"),
    ):
        yield


async def test_scores_are_weighted_and_uncounted_values_left_out(graph_repo: Neo4jRepository) -> None:
    await _write(
        graph_repo,
        _package("java_package/org", "JavaPackage",
                 type_hint_coverage=1.0, type_hint_measured=800),
        _package("ts_package/web", "TSPackage",
                 type_hint_coverage=0.5, type_hint_measured=200),
        _package("ts_package/legacy", "TSPackage", type_hint_coverage=0.0),
    )
    await _write(graph_repo, _package("ts_package/js", "TSPackage",
                                      type_hint_coverage=None, type_hint_measured=0))

    conventions = (await get_quality_scores(graph_repo, _PID))["conventions"]

    assert conventions["type_hint_coverage"] == pytest.approx(0.9)
    assert conventions["type_hint_measured"] == 1000


async def test_nothing_measured_reads_as_not_measured(graph_repo: Neo4jRepository) -> None:
    await _write(graph_repo, _package("ts_package/js", "TSPackage",
                                      type_hint_coverage=None, type_hint_measured=0,
                                      docstring_coverage=0.0, docstring_applicable=4))

    conventions = (await get_quality_scores(graph_repo, _PID))["conventions"]

    assert conventions["type_hint_coverage"] is None, "nothing measured is not 0% typed"
    assert conventions["docstring_coverage"] == 0.0, "the control: a measured zero stays a zero"


async def test_a_measurement_that_lapses_does_not_keep_its_old_number(
    graph_repo: Neo4jRepository,
) -> None:
    """The earlier analysis measured 0.4; the next one could not measure it. Absence must win."""
    await _write(graph_repo, _package("ts_package/web", "TSPackage",
                                      type_hint_coverage=0.4, type_hint_measured=10))
    await _write(graph_repo, _package("ts_package/web", "TSPackage",
                                      type_hint_coverage=None, type_hint_measured=0))

    conventions = (await get_quality_scores(graph_repo, _PID))["conventions"]

    assert conventions["type_hint_coverage"] is None


async def test_a_new_root_replaces_the_previous_rollup(
    graph_repo: Neo4jRepository, tmp_path: Path, worker_graph: None,
) -> None:
    old_root = _package("java_package/org", "JavaPackage", naming_style_score=1.0,
                        naming_judged=1, docstring_coverage=1.0, docstring_applicable=1,
                        style_consistency="high", name="org")
    await _write(graph_repo, old_root)
    before = (await get_quality_scores(graph_repo, _PID))["conventions"]
    assert (before["naming_style_score"], before["naming_judged"]) == (1.0, 1)
    for package, name in (("org.acme", "Good"), ("com.acme", "bad")):
        source = tmp_path / "src/main/java" / package.replace(".", "/") / f"{name}.java"
        source.parent.mkdir(parents=True)
        source.write_text(f"package {package};\npublic class {name} {{}}\n", encoding="utf-8")
    results = await asyncio.to_thread(
        run_analysis, tmp_path, _PID, ["java"], layers=["L1", "L3", "L6"],
    )
    for layer in ("L1_structure", "L3_metrics"):
        stats = await storage.store_layer_results(_PID, layer, results[layer])
        assert not stats.store_error, stats.store_error
    await graph_repo.query(
        "UNWIND range(1, $package_count) AS i "
        "CREATE (:Entity:CodePackage:JavaPackage {project_id: $pid, fqn: 'p::java_package/z' + i})",
        pid=_PID, package_count=HEADROOM * LARGEST_PACKAGE_GRAPH.nodes,
    )
    l6 = results["L6_conventions"]
    stats = await storage.store_layer_results(_PID, l6.layer, l6)
    assert not stats.store_error, stats.store_error

    after = (await get_quality_scores(graph_repo, _PID))["conventions"]
    assert (after["naming_style_score"], after["naming_judged"]) == (0.5, 2)
    rows = await graph_repo.query(
        "MATCH (p:CodePackage {project_id: $pid, fqn: $fqn}) RETURN properties(p) AS props",
        pid=_PID, fqn=old_root.fqn,
    )
    assert rows[0]["props"]["name"] == "org"
    assert rows[0]["props"].keys().isdisjoint(old_root.properties.keys() - {"name"})


async def test_only_a_complete_empty_rollup_clears_previous_scores(
    graph_repo: Neo4jRepository, tmp_path: Path, worker_graph: None,
) -> None:
    await _write(graph_repo, _package(
        "java_package/org", "JavaPackage", naming_style_score=1.0, naming_judged=1,
    ))
    await graph_repo.query(
        "CREATE (:Entity:CodePackage:JavaPackage {project_id: 'other', fqn: 'other::java_package/org', "
        "naming_style_score: '0.5', naming_judged: '2'})",
    )
    l3 = AnalysisResult(layer="L3_metrics", language=Language.JAVA)
    scoped = AffectedScope(
        changed_file_paths=frozenset(),
        changed_module_fqns=frozenset(),
        changed_package_fqns=frozenset(),
        affected_class_fqns=frozenset(),
        affected_function_fqns=frozenset(),
        structural_change=False,
    )
    for scope, expected in ((scoped, 1.0), (None, None)):
        result = ConventionPlugin().check_conventions(AnalysisContext(
            _PID, tmp_path, Language.JAVA, previous_results={l3.layer: l3}, affected_scope=scope,
        ))
        assert result is not None
        stats = await storage.store_layer_results(_PID, result.layer, result)
        assert not stats.store_error, stats.store_error
        scores = (await get_quality_scores(graph_repo, _PID))["conventions"]
        assert scores["naming_style_score"] == expected

    other = (await get_quality_scores(graph_repo, "other"))["conventions"]
    assert (other["naming_style_score"], other["naming_judged"]) == (0.5, 2)
