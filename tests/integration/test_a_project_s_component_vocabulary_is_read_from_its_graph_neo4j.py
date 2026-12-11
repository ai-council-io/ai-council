"""DF-7.3: a project's component vocabulary is read from its own graph (ADR-234, amendment DF-0.1).

The vocabulary is what a `defect-component-*` tag may name without being called foreign: the
project's architecture groups (`_` written as `-`) and the first directory of each file's path inside
its repository. Measured on the stand: paths are stored from the project root WITH the repository's
name (`ai-council/services/…`), and some without it, so the repository's own segment is dropped by
name (state-service's list, passed in as `repo_roots`) and never guessed from the graph.

Known-answer rows: `ui` (a top directory no group covers, the control the item names), a group
written with `_`, a file at the repository root (no directory — not a component), a project-root
file outside any repository, and another project's node that must not leak in.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import component_vocabulary
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "proj-df73"
OTHER = "proj-other"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _file(repo: Neo4jRepository, project_id: str, path: str) -> None:
    await repo.query(
        "CREATE (:Entity:File:BaseEntity {project_id: $pid, fqn: $fqn, path: $path})",
        pid=project_id, fqn=f"{project_id}::file/{path}", path=path,
    )


async def _group(repo: Neo4jRepository, project_id: str, name: str) -> None:
    await repo.query(
        "CREATE (:Entity:ArchGroup:BaseEntity {project_id: $pid, fqn: $fqn, name: $name})",
        pid=project_id, fqn=f"{project_id}::arch_group/{name}", name=name,
    )


@pytest.mark.asyncio
async def test_groups_and_first_directories_make_the_vocabulary(graph_repo: Neo4jRepository) -> None:
    await _group(graph_repo, PID, "graph_service")
    await _file(graph_repo, PID, "repo/services/graph-service/src/x.py")
    await _file(graph_repo, PID, "repo/ui/src/App.tsx")
    await _file(graph_repo, PID, "repo/Council_Hooks/src/main.rs")
    await _file(graph_repo, PID, "repo/README.md")
    await _file(graph_repo, PID, "AGENTS.md")
    await _file(graph_repo, PID, "scripts/run.sh")
    await _group(graph_repo, OTHER, "elsewhere_group")
    await _file(graph_repo, OTHER, "repo/elsewhere/x.py")

    found = await component_vocabulary.read(graph_repo, PID, repo_roots=["repo"])

    assert found["analysed"] is True
    assert found["groups"] == ["graph-service"]
    assert found["path_segments"] == ["council-hooks", "scripts", "services", "ui"]
    assert found["components"] == ["council-hooks", "graph-service", "scripts", "services", "ui"]
    assert "repo" not in found["components"]  # the repository's own name is not a component
    assert "elsewhere" not in found["components"]
    assert "elsewhere-group" not in found["components"]


@pytest.mark.asyncio
async def test_without_repository_names_the_first_segment_is_the_component(graph_repo: Neo4jRepository) -> None:
    await _file(graph_repo, PID, "repo/ui/src/App.tsx")

    found = await component_vocabulary.read(graph_repo, PID, repo_roots=[])

    assert found["path_segments"] == ["repo"]


@pytest.mark.asyncio
async def test_a_project_nobody_analysed_has_no_vocabulary(graph_repo: Neo4jRepository) -> None:
    await _file(graph_repo, OTHER, "repo/ui/src/App.tsx")

    found = await component_vocabulary.read(graph_repo, PID, repo_roots=["repo"])

    assert found == {"analysed": False, "groups": [], "path_segments": [], "components": []}
