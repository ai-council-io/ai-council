"""On a real Neo4j: a path names its file through ResolveFilePaths, and the brief's entity lookup cannot.

Two halves of one rule — "a file path reaches graph entities only through file_scope" (ADR-186):

* graph-service's `ResolveFilePaths` answers a path the way the hook's road does: a relative path,
  an absolute one from a checkout not named after its repository, and a path two repositories
  share, which names neither and says so;
* rag-service's `_RESOLVE_TARGET_CYPHER` — the lookup for what is NOT a file (an FQN, a name, a
  directory) — returns no ``:File`` for any spelling of its path, so a file cannot be resolved by a
  second set of rules again. The directory and the class are the controls: the lookup still finds
  what it exists for.
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ResolveFilePathsRequest
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from rag_service.enforcement import _RESOLVE_TARGET_CYPHER
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "11111111-1111-1111-1111-111111111111"
GZIP = "services/auth/src/main/java/org/acme/Gzip.java"
SHARED = "docs/README.md"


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
    rows = [
        {"fqn": f"{PID}::file/ai-council/{GZIP}", "path": f"ai-council/{GZIP}", "name": "Gzip.java",
         "label": "File"},
        {"fqn": f"{PID}::file/ai-council/{SHARED}", "path": f"ai-council/{SHARED}",
         "name": "README.md", "label": "File"},
        {"fqn": f"{PID}::file/billing/{SHARED}", "path": f"billing/{SHARED}", "name": "README.md",
         "label": "File"},
        {"fqn": f"{PID}::directory/ai-council/services/auth", "path": "ai-council/services/auth",
         "name": "auth", "label": "Directory"},
        {"fqn": f"{PID}::java_class/org.acme.Gzip", "path": None, "name": "Gzip", "label": "Class"},
    ]
    for row in rows:
        await repo.query(
            f"CREATE (n:Entity:{row['label']} {{fqn: $fqn, project_id: $pid, name: $name}}) "
            "SET n.path = $path",
            fqn=row["fqn"], pid=PID, name=row["name"], path=row["path"],
        )


async def _resolve(repo: Neo4jRepository, *paths: str) -> dict[str, Any]:
    async def _roots(*_a: Any, **_k: Any) -> tuple[str, ...]:  # noqa: ANN401
        return ("ai-council", "billing")

    with patch("graph_service.domain.repo_roots.repo_roots", _roots):
        response = await GraphServiceImpl(repository=repo).resolve_file_paths(
            ResolveFilePathsRequest(project_id=PID, paths=list(paths)),
        )
    return json.loads(response.json_payload)


async def _looked_up(repo: Neo4jRepository, target: str) -> list[str]:
    """What rag-service's entity lookup returns for ``target`` — the text it sends, run as is."""
    rows = await repo.query(
        _RESOLVE_TARGET_CYPHER,
        pid=PID, target=target, target_dotted=target.strip("/").replace("/", "."),
    )
    return [str(row["fqn"]) for row in rows]


async def test_a_path_names_its_file_from_the_root_with_or_without_its_repository(
    graph_repo: Neo4jRepository,
) -> None:
    answer = await _resolve(graph_repo, GZIP, f"ai-council/{GZIP}")

    files = answer["files"]
    assert {files[p]["fqn"] for p in (GZIP, f"ai-council/{GZIP}")} == {f"{PID}::file/ai-council/{GZIP}"}
    assert answer["ambiguous"] == {}


async def test_an_absolute_path_names_no_file_however_its_end_reads(graph_repo: Neo4jRepository) -> None:
    """`mcp_server.caller_paths` asks git before it asks here; what still arrives absolute has no evidence."""
    absolute = f"/home/dev/projects/ai_council/{GZIP}"

    answer = await _resolve(graph_repo, absolute)

    assert answer["files"][absolute] is None
    assert answer["ambiguous"] == {}


async def test_a_path_two_repositories_share_names_both_and_resolves_to_neither(
    graph_repo: Neo4jRepository,
) -> None:
    answer = await _resolve(graph_repo, SHARED, f"billing/{SHARED}")

    assert answer["files"][SHARED] is None
    assert answer["ambiguous"] == {SHARED: [f"ai-council/{SHARED}", f"billing/{SHARED}"]}
    assert answer["files"][f"billing/{SHARED}"]["path"] == f"billing/{SHARED}", (
        "the control: the project-root spelling names one of them"
    )


@pytest.mark.parametrize("spelling", [GZIP, f"ai-council/{GZIP}", "Gzip.java", SHARED])
async def test_the_brief_s_entity_lookup_never_returns_a_file(
    graph_repo: Neo4jRepository, spelling: str,
) -> None:
    assert not [fqn for fqn in await _looked_up(graph_repo, spelling) if "::file/" in fqn]


async def test_the_entity_lookup_still_finds_what_is_not_a_file(graph_repo: Neo4jRepository) -> None:
    assert await _looked_up(graph_repo, "services/auth") == [f"{PID}::directory/ai-council/services/auth"]
    assert await _looked_up(graph_repo, "Gzip") == [f"{PID}::java_class/org.acme.Gzip"]
