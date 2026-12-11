"""HK-D25 rule 8 against a real graph: the mark an unmeasured write stamps is what every read hands over beside the
entry, and the listing's filter finds exactly the marked set — held entries among it when asked.

The unit gate proves the statements carry the terms; only a real store proves `IS NOT NULL` over a property one node
has and its twin lacks. The measured twin is the control: a filter that lists it, or a delivery that marks it, is the
instrument answering for the wrong reason.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.claim_delivery import beside_entries
from graph_service.domain.held import LINE_UNMEASURED, EntryLayer
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import ListingLayers, list_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "25252525-2525-4525-8525-252525252525"
REASON = "this client names no session, so no reading of a working tree can be tied to it"
HELD = "this session read knowledge of branches that are not one line (feat/a, feat/b)"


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


async def _write(repo: Neo4jRepository, title: str, layer: EntryLayer) -> str:
    written = await create_knowledge(
        repo, PID, "note", title, f"{title}: the plan for the release.", affected_patterns=[], layer=layer,
    )
    return str(written["fqn"])


@pytest.mark.asyncio
async def test_every_read_hands_the_mark_over_beside_the_entry(graph_repo: Neo4jRepository) -> None:
    marked = await _write(graph_repo, "Unmeasured plan", EntryLayer(line_unmeasured=REASON))
    measured = await _write(graph_repo, "Measured plan", EntryLayer())

    beside = await beside_entries(graph_repo, [marked, measured])

    assert beside[marked][LINE_UNMEASURED] == REASON
    assert measured not in beside, "the control: an entry its writer measured carries no mark"


@pytest.mark.asyncio
async def test_the_listing_finds_exactly_the_marked_set(graph_repo: Neo4jRepository) -> None:
    marked = await _write(graph_repo, "Unmeasured plan", EntryLayer(line_unmeasured=REASON))
    held = await _write(
        graph_repo, "Held plan", EntryLayer(line_unmeasured=REASON, held_reason=HELD, held_lines=("feat/a", "feat/b")),
    )
    measured = await _write(graph_repo, "Measured plan", EntryLayer())

    everything = {e["fqn"] for e in (await list_knowledge(graph_repo, PID))["entries"]}
    asked = {
        e["fqn"]: e for e in (await list_knowledge(
            graph_repo, PID, layers=ListingLayers(only_line_unmeasured=True, include_held=True),
        ))["entries"]
    }

    assert {marked, measured} <= everything, "the control: the default listing sees both trusted entries"
    assert set(asked) == {marked, held}, "the filter lists the marked entries, held ones among them, and no other"
    assert asked[held]["held_reason"] == HELD
