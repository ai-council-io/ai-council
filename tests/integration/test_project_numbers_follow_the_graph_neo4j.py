"""On a real Neo4j: a project's summary numbers are served from the cache until a write names the project.

Every hop is the product's — `Neo4jRepository` and its `ObservedSession`, the real driver's
summaries, `ProjectSummaryRpcs` and `GetFindings` on the servicer. The controls are the ones the
broken versions answer differently: a pure read through `query()` (the path most reads take, on a
session that MAY write) must not drop the answer; a write to another project must not either; a
write through `query()`, through a batch transaction and through a delete must each be seen in the
next answer. The doubles in `test_a_confirmed_write_names_its_project.py` rest on this file for
what the driver answers.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import FindingsRequest, ProjectRequest
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

A = "0a0a0a0a-1111-4111-8111-000000000001"
B = "0b0b0b0b-2222-4222-8222-000000000002"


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


async def _function(repo: Neo4jRepository, pid: str, name: str, loc: int) -> None:
    await repo.batch_upsert("Function", [{
        "fqn": f"{pid}::python_function/{name}",
        "properties": {"project_id": pid, "name": name, "loc": loc},
    }])


async def _stats(servicer: GraphServiceImpl, pid: str) -> dict[str, Any]:
    return json.loads((await servicer.get_stats(ProjectRequest(project_id=pid))).json_payload)


class _CountingQueries:
    """How many statements the repository sent — a kept answer sends none."""

    def __init__(self, repo: Neo4jRepository) -> None:
        self.sent = 0
        self._query = repo.query

        async def counted(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
            self.sent += 1
            return await self._query(cypher, **params)

        repo.query = counted  # type: ignore[method-assign]


async def test_the_driver_says_which_statement_wrote(graph_repo: Neo4jRepository) -> None:
    async with graph_repo._get_session() as session:
        read = await session.run("MATCH (n {project_id: $pid}) RETURN count(n) AS c", {"pid": A})
        await read.data()
        write = await session.run("CREATE (n:Entity {project_id: $pid, fqn: $fqn})", {"pid": A, "fqn": f"{A}::x"})
        assert (await read.consume()).counters.contains_updates is False
        assert (await write.consume()).counters.contains_updates is True
        # A second consume answers again: the session reads every summary once more as it closes.
        assert (await write.consume()).counters.contains_updates is True


async def test_an_unwritten_project_is_answered_without_asking_the_store(graph_repo: Neo4jRepository) -> None:
    await _function(graph_repo, A, "fa", 10)
    servicer = GraphServiceImpl(graph_repo)
    first = await _stats(servicer, A)
    counting = _CountingQueries(graph_repo)
    await graph_repo.query("MATCH (n:Entity {project_id: $pid}) RETURN count(n) AS c", pid=A)
    counting.sent = 0
    assert await _stats(servicer, A) == first
    assert counting.sent == 0, "a pure read on a write-mode session dropped the kept answer"


async def test_a_batch_write_is_in_the_next_answer(graph_repo: Neo4jRepository) -> None:
    await _function(graph_repo, A, "fa", 10)
    servicer = GraphServiceImpl(graph_repo)
    assert (await _stats(servicer, A))["total_loc"] == 10
    await _function(graph_repo, A, "fb", 5)
    assert (await _stats(servicer, A))["total_loc"] == 15


async def test_a_cypher_write_and_a_delete_are_in_the_next_answer(graph_repo: Neo4jRepository) -> None:
    await _function(graph_repo, A, "fa", 10)
    servicer = GraphServiceImpl(graph_repo)
    assert (await _stats(servicer, A))["total_loc"] == 10
    await graph_repo.query(
        "MATCH (n:Entity {fqn: $fqn}) SET n.loc = 40", fqn=f"{A}::python_function/fa",
    )
    assert (await _stats(servicer, A))["total_loc"] == 40
    await graph_repo.query("MATCH (n:Entity {project_id: $pid}) DETACH DELETE n", pid=A)
    assert (await _stats(servicer, A))["total_loc"] == 0


async def test_a_write_to_another_project_keeps_this_answer(graph_repo: Neo4jRepository) -> None:
    await _function(graph_repo, A, "fa", 10)
    await _function(graph_repo, B, "fb", 7)
    servicer = GraphServiceImpl(graph_repo)
    await _stats(servicer, A)
    await _function(graph_repo, B, "fc", 1)
    counting = _CountingQueries(graph_repo)
    assert (await _stats(servicer, A))["total_loc"] == 10
    assert counting.sent == 0, "a write to B recomputed A"
    assert (await _stats(servicer, B))["total_loc"] == 8


async def test_the_health_score_and_findings_follow_a_finding(graph_repo: Neo4jRepository) -> None:
    await _function(graph_repo, A, "fa", 10)
    servicer = GraphServiceImpl(graph_repo)
    health_before = (await servicer.get_health_score(ProjectRequest(project_id=A))).json_payload
    findings_before = json.loads(
        (await servicer.get_findings(FindingsRequest(project_id=A))).json_payload,
    )
    await graph_repo.batch_upsert("Finding", [{
        "fqn": f"{A}::finding/sonar/1",
        "properties": {
            "project_id": A, "source": "sonarqube", "severity": "critical",
            "rule_key": "python:S1", "message": "m", "file_path": "a.py",
        },
    }])
    findings_after = json.loads((await servicer.get_findings(FindingsRequest(project_id=A))).json_payload)
    health_after = (await servicer.get_health_score(ProjectRequest(project_id=A))).json_payload
    assert len(findings_after["findings"]) == len(findings_before["findings"]) + 1
    assert health_after != health_before, "the critical finding did not reach the health score"
