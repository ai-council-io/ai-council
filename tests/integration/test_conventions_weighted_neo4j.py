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

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import NodeData
from ai_council_shared.graph_batch import batch_upsert_requests
from analysis_worker.storage import node_row
from graph_service.domain.quality import get_quality_scores
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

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
