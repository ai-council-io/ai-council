"""A pattern of many participants is written: its fqn fits the label's fqn index (Neo4j).

2026-11-27, the stand: L5 of two projects made of the host's whole `/projects` was not written —
`Neo.DatabaseError.Statement.ExecutionFailed: Property value is too large to index` on the
`DetectedPattern` fqn index, because the fqn spelled out every participant's name
(knowledge/note/f0c96e89fc9240a8a69e84bb867c5341). Here the producer's own fqn goes through the
product's own write path into a Neo4j with the product's indexes (the session fixture runs
`_ensure_indexes`; `batch_upsert` gives the label its fqn index).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest_asyncio
from ai_council_plugins.l5_patterns.common import _build_pattern_fqn
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PARTICIPANTS = 2_000


@pytest_asyncio.fixture
async def repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repository = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repository.query("MATCH (n {project_id: 'p-many'}) DETACH DELETE n")
        try:
            yield repository
        finally:
            await repository.query("MATCH (n {project_id: 'p-many'}) DETACH DELETE n")
            await repository.close()


async def test_a_pattern_of_many_participants_is_written(repo: Neo4jRepository) -> None:
    participants = [
        (f"p-many::java_class/org.big.module{i:04d}.Participant{i:04d}", "member") for i in range(PARTICIPANTS)
    ]
    fqn = _build_pattern_fqn("p-many", "observer", participants)

    row = {"fqn": fqn, "properties": {"project_id": "p-many", "type": "observer"}}
    await repo.batch_upsert("DetectedPattern", [row])

    rows = await repo.query("MATCH (n:DetectedPattern {fqn: $fqn}) RETURN count(n) AS c", fqn=fqn)
    assert rows[0]["c"] == 1
