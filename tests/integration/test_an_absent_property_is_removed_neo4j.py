"""On a real Neo4j: a property the producer names ABSENT is gone from the stored node.

The unit tests prove the servicer hands the repository `None` for an absent key; only the store can
prove what `SET n += {score: null}` does to a node that already holds `score`. Driven from the proto
request through the real servicer and the real repository, so every hop of the write is the one the
service runs.

The control is the old behaviour, kept on purpose: OMITTING the key leaves the stored value in
place. That is the defect the absence channel exists for — "not measured" could never reach a node
that once held a number — and without this control a store that ignored the write altogether would
pass the removal test too.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import UpsertNodeRequest
from ai_council_shared.graph_batch import NodeRow, batch_upsert_requests
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

_FQN = "p::quality/security"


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


def _node(absent: list[str] | None = None, **properties: str) -> UpsertNodeRequest:
    return UpsertNodeRequest(
        fqn=Fqn(value=_FQN), label="QualityScore", project_id="p",
        properties=dict(properties), absent_properties=absent or [],
    )


async def _stored(repo: Neo4jRepository) -> dict[str, Any]:
    rows = await repo.query("MATCH (n:QualityScore {fqn: $fqn}) RETURN properties(n) AS p", fqn=_FQN)
    assert len(rows) == 1
    return dict(rows[0]["p"])


async def _batch(repo: Neo4jRepository, node: UpsertNodeRequest) -> None:
    servicer = GraphServiceImpl(repository=repo)
    row = NodeRow(
        fqn=node.fqn.value, label=node.label, project_id=node.project_id,
        properties=dict(node.properties), absent_properties=tuple(node.absent_properties),
    )
    for request in batch_upsert_requests(nodes=[row]):
        await servicer.batch_upsert(request)


async def _single(repo: Neo4jRepository, node: UpsertNodeRequest) -> None:
    await GraphServiceImpl(repository=repo).upsert_node(node)


@pytest.mark.parametrize("write", [_batch, _single], ids=["BatchUpsert", "UpsertNode"])
class TestAbsenceRemovesTheStoredValue:
    async def test_an_absent_key_is_removed(self, graph_repo: Neo4jRepository, write: Any) -> None:
        await write(graph_repo, _node(score="0.5", attribute="security"))
        await write(graph_repo, _node(["score"], attribute="security"))
        stored = await _stored(graph_repo)
        assert "score" not in stored, f"the stale value survived: {stored}"
        assert stored["attribute"] == "security"
        assert stored["project_id"] == "p"

    async def test_an_omitted_key_keeps_its_old_value(
        self, graph_repo: Neo4jRepository, write: Any,
    ) -> None:
        """The control, and the defect this channel exists for: omission is not removal."""
        await write(graph_repo, _node(score="0.5"))
        await write(graph_repo, _node(attribute="security"))
        assert (await _stored(graph_repo))["score"] == "0.5"

    async def test_identity_survives_a_producer_that_names_it_absent(
        self, graph_repo: Neo4jRepository, write: Any,
    ) -> None:
        await write(graph_repo, _node(score="0.5"))
        await write(graph_repo, _node(["project_id", "fqn", "score"]))
        stored = await _stored(graph_repo)
        assert stored["project_id"] == "p"
        assert stored["fqn"] == _FQN
