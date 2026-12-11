"""On a real Neo4j: who sees a draft — the table of cases, for the predicate every reader carries.

`draft_visibility_filter` is written without a disjunction because of how Neo4j plans one beside an index
seek (knowledge/note/9bdce8a557d84e7abda3ef48fe905b4c); the plan is held by the plan gate
(`test_a_sweep_statement_seeks_whatever_the_statistics_say_neo4j.py`). What this holds is the answer: an
entry that is not a draft reaches everyone, a draft reaches the user who owns it, and a draft nobody owns
reaches no one — the predicate has no answer for it, so neither a read nor a negated read keeps it.

WHAT TURNS THESE RED: a non-draft hidden (a CASE with no ELSE, `is_draft` read as if NULL were a value); a
draft shown to a reader who does not own it or who names no user; an ownerless draft given an answer — true
shows it to a reader with no identity, false shows it to a negated read.

Not seen here: the other three terms of `delivery_visibility_filter`, whether a query carries the predicate
at all (the gates of `tests/unit/test_graph_service` hold that), and a draft whose owner is stored as the
empty string: it equals the identity of a reader who names no user, and the table has no such entry.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from itertools import product
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.drafts import delivery_visibility_filter, draft_visibility_filter
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "p-drafts"
#: What `is_draft` holds: nothing, the one spelling that means a draft, and two that do not.
IS_DRAFT = (None, "true", "false", "")
OWNERS = (None, "u-1", "u-2")
READERS = ("u-1", "u-2", "")
ENTRIES = {
    f"{PID}::knowledge/note/{i}": case for i, case in enumerate(product(IS_DRAFT, OWNERS))
}


def _sees(is_draft: str | None, owner: str | None, reader: str) -> bool | None:
    """What the predicate owes for one entry and one reader; None where it has no answer."""
    if is_draft != "true":
        return True
    return None if owner is None else owner == reader


def _expected(reader: str) -> dict[str, bool | None]:
    return {fqn: _sees(is_draft, owner, reader) for fqn, (is_draft, owner) in ENTRIES.items()}


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        for fqn, (is_draft, owner) in ENTRIES.items():
            await repo.query(
                "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, title: $fqn, type: 'note', "
                "content: 'body', content_hash: 'h'}) SET k.is_draft = $is_draft, k.draft_owner_id = $owner",
                fqn=fqn, pid=PID, is_draft=is_draft, owner=owner,
            )
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _kept(repo: Neo4jRepository, condition: str, reader: str) -> set[str]:
    rows = await repo.query(
        f"MATCH (k:KnowledgeEntry {{project_id: $pid}}) WHERE {condition} RETURN k.fqn AS fqn", pid=PID, uid=reader,
    )
    return {row["fqn"] for row in rows}


@pytest.mark.parametrize("reader", READERS)
async def test_the_predicate_answers_the_table(graph: Neo4jRepository, reader: str) -> None:
    rows = await graph.query(
        f"MATCH (k:KnowledgeEntry {{project_id: $pid}}) RETURN k.fqn AS fqn, {draft_visibility_filter('k')} AS sees",
        pid=PID, uid=reader,
    )

    assert {row["fqn"]: row["sees"] for row in rows} == _expected(reader)


@pytest.mark.parametrize("reader", READERS)
async def test_a_read_keeps_what_its_reader_may_see(graph: Neo4jRepository, reader: str) -> None:
    seen = {fqn for fqn, sees in _expected(reader).items() if sees}
    assert len(seen) < len(ENTRIES), "the table hides nothing from this reader — no read could answer wrongly"

    assert await _kept(graph, draft_visibility_filter("k"), reader) == seen
    assert await _kept(graph, delivery_visibility_filter("k"), reader) == seen, (
        "none of these entries is deleted, archived or provisional — the delivery predicate keeps what the "
        "draft predicate keeps"
    )


@pytest.mark.parametrize("reader", READERS)
async def test_a_negated_read_keeps_only_another_user_s_draft(graph: Neo4jRepository, reader: str) -> None:
    hidden = {fqn for fqn, sees in _expected(reader).items() if sees is False}
    assert hidden, "the table holds no draft owned by somebody else"

    assert await _kept(graph, f"NOT {draft_visibility_filter('k')}", reader) == hidden
