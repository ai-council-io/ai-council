"""On a real Neo4j: a problem in a TEST file inherits no blast radius from its package.

Keycloak, 2026-09-23 (`knowledge/note/d6f03f26e09e4573ba2edc051c8bad69`, item 4): `PicocliTest.java`
ranked fifth among the riskiest refactor targets with a blast radius of 812. Java test classes share
the package name of the code they test, so the file resolved to the production package and took its
812 transitive dependents. Nothing depends on a test file: changing it breaks no one.

The mark read is the one the write path puts on the File node (`is_test` = "true", the string
`node_row` writes). The control — a production file in the same package — keeps its radius.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.quality import KindPage, get_problems_by_kind, get_riskiest_problems
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

_PID = "p"

_GRAPH = """
CREATE (pkg:CodePackage:Entity {project_id: $pid, fqn: 'p::java_package/org.acme.cli'})
CREATE (d1:CodePackage:Entity {project_id: $pid, fqn: 'p::java_package/org.acme.a'})-[:DEPENDS_ON]->(pkg)
CREATE (d2:CodePackage:Entity {project_id: $pid, fqn: 'p::java_package/org.acme.b'})-[:DEPENDS_ON]->(pkg)
CREATE (d3:CodePackage:Entity {project_id: $pid, fqn: 'p::java_package/org.acme.c'})-[:DEPENDS_ON]->(d1)
CREATE (pkg)-[:CONTAINS]->(:CodeModule:Entity {project_id: $pid, fqn: 'p::m/Picocli'})
        -[:MAPPED_TO]->(:File:Entity {project_id: $pid, fqn: 'p::file/Picocli.java', path: 'src/main/Picocli.java'})
CREATE (pkg)-[:CONTAINS]->(:CodeModule:Entity {project_id: $pid, fqn: 'p::m/PicocliTest'})
        -[:MAPPED_TO]->(:File:Entity {project_id: $pid, fqn: 'p::file/PicocliTest.java',
                                      path: 'src/test/PicocliTest.java', is_test: 'true'})
CREATE (:ArchSmell:Finding:Entity {project_id: $pid, fqn: 'p::smell/long_method:a', smell_type: 'long_method',
                                   severity: 'medium', file_path: 'src/main/Picocli.java'})
CREATE (:ArchSmell:Finding:Entity {project_id: $pid, fqn: 'p::smell/long_method:b', smell_type: 'long_method',
                                   severity: 'medium', file_path: 'src/test/PicocliTest.java'})
"""


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        await repo.query(_GRAPH, pid=_PID)
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def test_a_test_file_is_ranked_without_its_packages_dependents(graph_repo: Neo4jRepository) -> None:
    hotspots = {h["file_path"]: h for h in (await get_riskiest_problems(graph_repo, _PID))["hotspots"]}

    assert hotspots["src/main/Picocli.java"]["blast_radius"] == 3, "the control keeps its three dependents"
    assert hotspots["src/test/PicocliTest.java"]["blast_radius"] == 0
    assert hotspots["src/test/PicocliTest.java"]["package"] == "p::java_package/org.acme.cli", (
        "the package is still named — only the radius is the test file's own"
    )


async def test_the_kind_listing_agrees(graph_repo: Neo4jRepository) -> None:
    page = await get_problems_by_kind(graph_repo, _PID, KindPage("long_method"))
    rows = {p["file_path"]: p for p in page["problems"]}

    assert rows["src/main/Picocli.java"]["blast_radius"] == 3
    assert rows["src/test/PicocliTest.java"]["blast_radius"] == 0
