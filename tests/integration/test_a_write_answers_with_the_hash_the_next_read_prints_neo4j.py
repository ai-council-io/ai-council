"""The hash a knowledge write answers with is the hash the next read prints — on a real graph.

An editor sends the hash it holds as `expected_content_hash`, and the write refuses on a mismatch
(AF-82). So the hash a write hands back is useful only if it is the one the node holds: a hash
the writer computed but did not store would make the very next guarded write refuse a body
nobody else touched. A recording fake answers whatever the test planted, so the comparison is
made here, against Neo4j, between the write's answer and an independent read — and the hash is
then recomputed from the stored fields to show the node describes itself.
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.content_hash import knowledge_content_hash
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "55555555-5555-5555-5555-555555555555"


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


async def _read_hash(repo: Neo4jRepository, fqn: str) -> str:
    entry = await get_knowledge(repo, PID, fqn)
    assert "error" not in entry, entry
    return str(entry["content_hash"])


async def _self_described(repo: Neo4jRepository, fqn: str) -> str:
    rows = await repo.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN properties(k) AS p", fqn=fqn)
    p: dict[str, Any] = dict(rows[0]["p"])
    return knowledge_content_hash(
        entry_type=p["type"], title=p["title"], content=p["content"], fmt=p["format"],
        tags=json.loads(p.get("tags") or "[]"),
        affected_patterns=json.loads(p.get("affected_patterns") or "[]"),
    )


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheAnswerIsWhatTheNodeHolds:
    async def test_create_then_three_kinds_of_update(self, graph_repo: Neo4jRepository) -> None:
        created = await create_knowledge(
            graph_repo, PID, "note", "Hash probe", "First body.\n", "markdown", ["probe"], [],
        )
        fqn = str(created["fqn"])
        assert created.get("content_hash") == await _read_hash(graph_repo, fqn)

        steps: list[dict[str, Any]] = [
            {"content": "First body.\n\nA second paragraph.\n"},
            {"tags": ["probe", "hash"]},
            {"title": "Hash probe (renamed)"},
        ]
        seen = {created["content_hash"]}
        for step in steps:
            held = await _read_hash(graph_repo, fqn)
            result = await update_knowledge(graph_repo, PID, fqn, expected_content_hash=held, **step)
            assert "error" not in result, result
            answered = result.get("content_hash")
            assert answered == await _read_hash(graph_repo, fqn), step
            assert answered == await _self_described(graph_repo, fqn), step
            assert answered not in seen, f"the hash did not move on {step}"
            seen.add(str(answered))

    async def test_the_hash_from_one_answer_guards_the_next_write(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The use the field exists for: chain two guarded writes on answers alone."""
        created = await create_knowledge(graph_repo, PID, "note", "Chain probe", "One.\n", "markdown", [], [])
        fqn = str(created["fqn"])

        first = await update_knowledge(
            graph_repo, PID, fqn, content="One.\n\nTwo.\n",
            expected_content_hash=str(created["content_hash"]),
        )
        second = await update_knowledge(
            graph_repo, PID, fqn, content="One.\n\nTwo.\n\nThree.\n",
            expected_content_hash=str(first["content_hash"]),
        )

        assert "conflict" not in first and "conflict" not in second, (first, second)
        # Control: an answer one write old is refused, so the guard is live.
        stale = await update_knowledge(
            graph_repo, PID, fqn, content="lost\n", expected_content_hash=str(first["content_hash"]),
        )
        assert stale.get("conflict") == "content_hash_mismatch"

    async def test_a_store_over_an_existing_title_answers_with_the_new_hash(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await create_knowledge(graph_repo, PID, "note", "Upsert probe", "Old.\n", "markdown", [], [])

        result = await create_knowledge(
            graph_repo, PID, "note", "Upsert probe", "New.\n", "markdown", [], [], upsert_by_title=True,
        )

        assert result.get("upserted") is True
        assert result.get("content_hash") == await _read_hash(graph_repo, str(result["fqn"]))
