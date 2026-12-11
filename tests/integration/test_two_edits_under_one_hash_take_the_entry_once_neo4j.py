"""Edits sent under one ``expected_content_hash`` take the entry once — on a real graph, all at the same moment.

The hash a caller sends says "write over the text I read, or not at all" (AF-82), and taking a roadmap item is
exactly that (ADR-236, decision 6): two sessions that read one version must not both win. Checked one after the
other, the guard holds already — the second sees the first's hash. The hole was the window between the check and
the write (defect 5ff834aa): with revisions off, the hash was compared in Python and the write matched the entry
unconditionally, so writers that all passed the check all wrote, and only the last body survived.

So the writers here are held at a barrier AFTER every one of them has read and passed the check, and released into
the write together, each on its own session of the driver: what decides is the write itself.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.knowledge import entries
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "57575757-5757-5757-5757-575757575757"
WRITERS = 6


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


async def _all_at_once(repo: Neo4jRepository, fqn: str, held: str, edits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run the edits together, each under ``held``, released into the write only once every one has passed the
    check before it."""
    barrier = asyncio.Barrier(len(edits))
    real_write = entries._write_edit

    async def after_every_check(*args: Any, **kwargs: Any) -> Any:
        await barrier.wait()
        return await real_write(*args, **kwargs)

    with patch.object(entries, "_write_edit", after_every_check):
        return list(await asyncio.gather(*(
            update_knowledge(repo, PID, fqn, expected_content_hash=held, **edit) for edit in edits
        )))


@pytest.mark.integration
@pytest.mark.asyncio
class TestOneHashOneWinner:
    async def test_writers_released_together_leave_one_edit_and_refuse_the_rest(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        created = await create_knowledge(
            graph_repo, PID, "note", "RM-9.1 · Take me", "Open item.\n", "markdown",
            ["rm-program", "rm-item", "status-open"], [],
        )
        fqn, held = str(created["fqn"]), str(created["content_hash"])
        edits = [
            {"tags": ["rm-program", "rm-item", "status-in-progress"], "content": f"Open item.\n\nTaken: session {n}.\n"}
            for n in range(WRITERS)
        ]

        results = await _all_at_once(graph_repo, fqn, held, edits)

        won = [r for r in results if "error" not in r]
        refused = [r for r in results if "error" in r]
        assert len(won) == 1, results
        assert len(refused) == WRITERS - 1, results
        stored = await get_knowledge(graph_repo, PID, fqn)
        # Every refusal is the one a caller gets from the check before the write, naming the hash that won.
        for refusal in refused:
            assert refusal.get("conflict") == "content_hash_mismatch", refusal
            assert refusal.get("current_content_hash") == stored["content_hash"], refusal
        # The body stored is the winner's, whole — not another writer's over it.
        assert stored["content_hash"] == won[0]["content_hash"]
        winner = results.index(won[0])
        assert stored["content"] == edits[winner]["content"]

    async def test_the_refused_writer_takes_it_by_reading_again(self, graph_repo: Neo4jRepository) -> None:
        """The refusal is the way forward, not a dead end: re-read, and the hash it names is accepted."""
        created = await create_knowledge(graph_repo, PID, "note", "RM-9.2 · Read again", "One.\n", "markdown", [], [])
        fqn, held = str(created["fqn"]), str(created["content_hash"])

        first, second = await _all_at_once(graph_repo, fqn, held, [{"content": "Two.\n"}, {"content": "Three.\n"}])

        refused = first if "error" in first else second
        retried = await update_knowledge(
            graph_repo, PID, fqn, content="Four.\n", expected_content_hash=str(refused["current_content_hash"]),
        )
        assert "error" not in retried, retried
        assert (await get_knowledge(graph_repo, PID, fqn))["content"] == "Four.\n"

    async def test_writers_without_a_hash_still_all_write(self, graph_repo: Neo4jRepository) -> None:
        """Control: a caller that sent no hash asked for no guard (AF-82 lets it pass) — the condition is the
        caller's, not a new refusal for everyone."""
        created = await create_knowledge(graph_repo, PID, "note", "RM-9.3 · Unguarded", "One.\n", "markdown", [], [])
        fqn = str(created["fqn"])

        results = await _all_at_once(graph_repo, fqn, "", [{"content": "Two.\n"}, {"content": "Three.\n"}])

        assert all("error" not in r for r in results), results
