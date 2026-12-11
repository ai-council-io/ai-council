"""A blind reader is not shown what the base says about supersession — on every knowledge read
(ADR-195, KC-2.6, R-KR-20).

The known-answer set of the knowledge review is the base's own declared supersessions, and a
reviewer shown the declaration answers right without judging. graph-service is where the
declaration becomes something a reader sees: one projection (`KNOWLEDGE_CONTRADICTIONS_PROJECTION`)
spliced into every knowledge read, and everything downstream — the list labels, the brief's
warnings, the ranking penalty — is computed from what it returns.

Pinned against a real Neo4j, through the real readers and the real repository: a supersession
declared by the real writer reaches an ordinary reader on every read, and reaches nothing inside
``reading_blind`` — so the repository passes the posture to every query, and the projection reads
it. The entry's own words are the control: the stale entry's body is the same for both readers.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.blind_reading import reading_blind
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.knowledge.reads import (
    get_knowledge,
    get_knowledge_batch,
    get_knowledge_for_briefing,
    get_knowledge_for_entity,
)
from graph_service.domain.supersessions import declare_supersession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-20")]

PID = "proj-blind"
FUNCTION = f"{PID}::python_function/a.x.f"
STALE = f"{PID}::knowledge/note/old-claim"
NEWER = f"{PID}::knowledge/note/new-claim"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Two entries documenting one function; the newer one replaces the older, declared."""
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo.upsert_node("Function", FUNCTION, {
                "project_id": PID, "name": "f", "file_path": "ai-council/a/x.py",
            })
            for fqn, body in ((STALE, "the cache lives for an hour"), (NEWER, "the cache lives a day")):
                await repo.upsert_node("KnowledgeEntry", fqn, {
                    "project_id": PID, "title": f"title of {fqn.rsplit('/', 1)[-1]}", "type": "note",
                    "content": body, "content_hash": f"hash-{fqn[-3:]}", "tags": "[]",
                    "created_at": "2026-10-01T10:00:00Z", "updated_at": "2026-10-01T10:00:00Z",
                })
                await repo.query(
                    "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
                    k=fqn, f=FUNCTION,
                )
            await declare_supersession(
                repo, PID, STALE, NEWER, "the TTL moved to a day", "2026-10-01T11:00:00Z",
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _contradictions(entry: dict[str, Any]) -> list[Any]:
    return list(entry.get("contradictions") or [])


async def _reads(repo: Neo4jRepository) -> dict[str, dict[str, Any]]:
    """The stale entry as each knowledge read returns it."""
    listed = await list_knowledge(repo, PID)
    batch = await get_knowledge_batch(repo, PID, [STALE], line=None)
    return {
        "get_knowledge": await get_knowledge(repo, PID, STALE),
        "list_knowledge": next(e for e in listed["entries"] if e["fqn"] == STALE),
        "get_knowledge_batch": next(e for e in batch["entries"] if e["fqn"] == STALE),
        "get_knowledge_for_entity": next(
            e for e in await get_knowledge_for_entity(repo, PID, FUNCTION) if e["fqn"] == STALE
        ),
        "get_knowledge_for_briefing": next(
            e for e in await get_knowledge_for_briefing(repo, PID, FUNCTION) if e["fqn"] == STALE
        ),
    }


async def test_an_ordinary_reader_is_told_on_every_read(graph: Neo4jRepository) -> None:
    for read, entry in (await _reads(graph)).items():
        [link] = _contradictions(entry)
        assert link["fqn"] == NEWER and link["direction"] == "this_is_stale", read


async def test_a_blind_reader_is_told_on_no_read(graph: Neo4jRepository) -> None:
    with reading_blind():
        reads = await _reads(graph)

    for read, entry in reads.items():
        assert _contradictions(entry) == [], read


async def test_the_entry_s_own_words_reach_both_readers(graph: Neo4jRepository) -> None:
    seen = await get_knowledge(graph, PID, STALE)
    with reading_blind():
        blind = await get_knowledge(graph, PID, STALE)

    assert blind["content"] == seen["content"] == "the cache lives for an hour"
    assert blind["title"] == seen["title"]
