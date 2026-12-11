"""On a real Neo4j: `VectorSources` names exactly the FQNs whose source is gone (ADR-191).

The unit half answers the query from a double written to the same belief as the query; here the
query meets the store. Planted: a live class, a knowledge entry the graph soft-deleted, an archived
one (archiving is reversible — live), one FQN carried by a retired entry AND a live one (a live
source is a live source), a live node of ANOTHER project (the lookup has no project: whether a
vector's source exists does not depend on which project asks), an overlay node, and an FQN nothing
carries. Only the retired and the absent may be named; every other FQN asked must come back
unnamed, which is what keeps its point.

That the lookup is an index seek and not a store walk is held by
`test_no_lookup_by_fqn_scans_the_graph_neo4j.py`, whose population is every `.query(` call in
graph-service — `vector_sources.VECTOR_SOURCES_CYPHER` among them.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import VectorSourcesRequest, VectorSourcesResponse
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"

LIVE_CLASS = f"{PID}::python_class/a.A"
RETIRED = f"{PID}::knowledge/note/retired"
ARCHIVED = f"{PID}::knowledge/note/archived"
BOTH = f"{PID}::knowledge/note/both"
OTHER_PROJECTS = f"{OTHER}::python_function/b.f"
OVERLAY = f"{PID}::overlay/repo/feature::python_class/c.C"
ABSENT = f"{PID}::endpoint/GET /gone"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await _seed(repo)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _seed(repo: Neo4jRepository) -> None:
    await repo.query(
        "CREATE (:Entity:Class {fqn: $live, project_id: $pid}) "
        "CREATE (:Entity:KnowledgeEntry {fqn: $retired, project_id: $pid, "
        "        deleted_at: '2026-09-01T00:00:00Z'}) "
        "CREATE (:Entity:KnowledgeEntry {fqn: $archived, project_id: $pid, "
        "        archived_at: '2026-09-01T00:00:00Z'}) "
        "CREATE (:Entity:KnowledgeEntry {fqn: $both, project_id: $pid, "
        "        deleted_at: '2026-09-01T00:00:00Z'}) "
        "CREATE (:Entity:KnowledgeEntry {fqn: $both, project_id: $pid}) "
        "CREATE (:Entity:Function {fqn: $other_fqn, project_id: $other}) "
        "CREATE (:Entity:Class {fqn: $overlay, project_id: $overlay_scope})",
        live=LIVE_CLASS, retired=RETIRED, archived=ARCHIVED, both=BOTH, other_fqn=OTHER_PROJECTS,
        other=OTHER, overlay=OVERLAY, overlay_scope=f"{PID}::overlay/repo/feature", pid=PID,
    )


async def test_only_the_fqns_whose_source_is_gone_are_named(graph_repo: Neo4jRepository) -> None:
    asked = [LIVE_CLASS, RETIRED, ARCHIVED, BOTH, OTHER_PROJECTS, OVERLAY, ABSENT]

    response = await GraphServiceImpl(repository=graph_repo).vector_sources(
        VectorSourcesRequest(fqns=asked),
    )
    answer = VectorSourcesResponse().parse(bytes(response))

    assert list(answer.absent) == [ABSENT]
    assert list(answer.retired) == [RETIRED]


async def test_the_control_a_store_that_lost_the_class_names_it(graph_repo: Neo4jRepository) -> None:
    """The positive control of the one above: the same question after the class is deleted must
    name it, or "unnamed" would mean nothing more than "the query answers nobody"."""
    await graph_repo.query("MATCH (n {fqn: $fqn}) DETACH DELETE n", fqn=LIVE_CLASS)

    response = await GraphServiceImpl(repository=graph_repo).vector_sources(
        VectorSourcesRequest(fqns=[LIVE_CLASS, ARCHIVED]),
    )

    assert (list(response.absent), list(response.retired)) == ([LIVE_CLASS], [])
