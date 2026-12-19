"""Both branch cache cleanup paths accept records that already have graph links."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branch_inference import inference_fqn, read_inference, record_inference
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, HUGE_CRM

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration
PROJECT = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
RECORDS = HEADROOM * HUGE_CRM.branches


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncIterator[Neo4jRepository]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as settings:
        settings.neo4j_database = "neo4j"
        try:
            yield repo
        finally:
            await repo.query("MATCH (n {project_id: $project}) DETACH DELETE n", project=PROJECT)
            await repo.close()


async def _seed_cache(repo: Neo4jRepository) -> None:
    await record_inference(
        repo, project_id=PROJECT, repo_id=REPO, records=[{"name": "gone"}],
        finished=True, default_branch="main", shallow=False, recipe="original",
    )
    await repo.query(
        """
        MATCH (record:BranchInference {fqn: $fqn})
        CREATE (:KnowledgeEntry {project_id: $project})-[:DOCUMENTS]->(record)
        CREATE (:Ticket {project_id: $project})-[:MENTIONS]->(record)
        WITH record
        UNWIND range(1, $remaining) AS idx
        CREATE (:BranchInference:Entity {
            project_id: $project, repo_id: $repo, name: 'gone-' + toString(idx),
            fqn: $fqn + '-' + toString(idx)
        })
        """,
        project=PROJECT, repo=REPO, fqn=inference_fqn(PROJECT, REPO, "gone"),
        remaining=RECORDS - 1,
    )


@pytest.mark.parametrize(("recipe", "finished"), [("original", True), ("changed", False)], ids=["stale", "foreign"])
async def test_cache_eviction_preserves_link_sources(
    graph_repo: Neo4jRepository, recipe: str, finished: bool,
) -> None:
    await _seed_cache(graph_repo)

    written, dropped = await record_inference(
        graph_repo, project_id=PROJECT, repo_id=REPO, records=[{"name": "main", "branch_tip": "new"}],
        finished=finished, default_branch="main", shallow=False, recipe=recipe,
    )

    assert (written, dropped) == (1, RECORDS)
    cache = await read_inference(graph_repo, project_id=PROJECT, repo_id=REPO)
    assert [(row["name"], row["branch_tip"]) for row in cache.records] == [("main", "new")]
    assert cache.recipe == recipe
    assert cache.landed is finished
    assert await graph_repo.query(
        """
        MATCH (source {project_id: $project})
        WHERE source:KnowledgeEntry OR source:Ticket
        RETURN labels(source) AS labels ORDER BY labels
        """,
        project=PROJECT,
    ) == [{"labels": ["KnowledgeEntry"]}, {"labels": ["Ticket"]}]
