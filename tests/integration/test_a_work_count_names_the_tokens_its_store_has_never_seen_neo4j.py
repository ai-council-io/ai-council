"""The work counter names the tokens its store has never seen (KR-24, ADR-195).

A statement that reads a property key or a relationship type the store has never held pays, in a
`PROFILE` count, one store access per row it reads; once anything has written that token, it pays
none. So the same pass costs more on a younger store: the ten-times sweep world of KR-12 counted
15 132 accesses more per arm in a run of its own than after four other files had written those
tokens (2026-10-30, defect `c62a18a2`), on the same plans. Unlike a missing label index, such a store
is one the product makes itself — a fresh installation, before its first write of that property —
so the counter does not refuse it. It NAMES it: Neo4j's planner says so in a notification of class
UNRECOGNIZED, which the counter keeps per statement in `Work.unknown_tokens`, and `str(Work)` always
says in how many statements, zero included.

That needs a driver that delivers those notifications. The product's driver mutes them on purpose
(`Neo4jRepository.connect`: ordinary for its graph, thousands a day in its log), so a count on it
would name nothing and look clean. The counter checks its own driver first and refuses one that mutes
them.

Neo4j names nothing for a statement that writes (measured 2026-10-30 on 5.26.30: `query_type` "w",
no notification, even for a token the statement only reads — defect `92e4bb38`). An empty set there
would read as "every token known", so such a statement is a third state, not judged
(`Work.unjudged_writes`), and what judges it is the store: before it counts, a count takes the
store's tokens (`Work.store_tokens`), and two counts on the same plans and the same tokens pay the
same; `Work.tokens_beyond` names what one store holds that the other does not. What each test here
holds:

- a key nobody wrote and a relationship type nobody wrote are each named with the statement that read
  them, through a plain query and through a write transaction; a known key is not; and the same
  statement names nothing once the key is written, in the next count;
- a count on the driver the product itself builds is refused by name; one on a bare driver counts;
- a writing statement that reads a key nobody wrote is marked not judged and named nowhere else, while
  a reading statement of the same key names it;
- a count's snapshot holds the store's tokens, not what is in use: a key, a relationship type and a
  label written after one count are named by the next against it, the type and label after the last
  relationship and node carrying them are gone, and nothing is named the other way.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import MutedNotificationsError, WorkCountingRepository

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "dddddddd-1111-2222-3333-444444444444"
#: This test's own label and tokens. The key is written once, by the test that proves writing it ends
#: the notification; the relationship type is never written; nothing else in any test reads either.
LABEL = "WorkCountTokenProbe"
UNKNOWN_KEY = "work_count_token_probe_key"
UNKNOWN_TYPE = "WORK_COUNT_TOKEN_PROBE"
NODES = 5

READ_UNKNOWN_KEY = (
    f"// work-count-probe:unknown-key\nMATCH (p:{LABEL} {{project_id: $pid}}) RETURN p.{UNKNOWN_KEY} AS v"
)
READ_UNKNOWN_TYPE = (
    f"// work-count-probe:unknown-type\n"
    f"MATCH (p:{LABEL} {{project_id: $pid}})-[:{UNKNOWN_TYPE}]->(q) RETURN count(q) AS n"
)
READ_KNOWN_KEY = f"// work-count-probe:known-key\nMATCH (p:{LABEL} {{project_id: $pid}}) RETURN p.fqn AS v"

#: Read by a writing and a reading statement, written by nothing: the reading one proves it was still
#: unknown after the writing one ran.
READ_BY_A_WRITE = "work_count_write_probe_reads"
WRITE_READING_AN_UNKNOWN_KEY = (
    f"// work-count-probe:write-reading-unknown\n"
    f"MATCH (p:{LABEL} {{project_id: $pid}}) WHERE p.{READ_BY_A_WRITE} IS NULL SET p.work_count_write_probe_mark = 1"
)
READ_WHAT_THE_WRITE_READ = (
    f"// work-count-probe:read-what-the-write-read\n"
    f"MATCH (p:{LABEL} {{project_id: $pid}}) RETURN p.{READ_BY_A_WRITE} AS v"
)
#: Written once, between two counts, by the snapshot test alone.
NEW_KEY = "work_count_snapshot_probe_key"
NEW_TYPE = "WORK_COUNT_SNAPSHOT_PROBE"
GONE_LABEL = "WorkCountSnapshotProbeGone"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _world(repo: WorkCountingRepository) -> None:
    """``NODES`` nodes of this test's label, written through the write path as the product writes."""
    async with repo.write_transaction(LABEL) as tx:
        await tx.query(
            f"UNWIND range(1, $n) AS i MERGE (p:{LABEL} {{fqn: $pid + '::token-probe/' + toString(i)}}) "
            "SET p:Entity, p:BaseEntity, p.project_id = $pid",
            n=NODES,
            pid=PID,
        )


async def test_a_token_the_store_has_never_seen_is_named_with_the_statement_that_read_it(
    graph: WorkCountingRepository,
) -> None:
    await _world(graph)

    async with graph.counting(PID) as work:
        await graph.query(READ_UNKNOWN_KEY, pid=PID)
        async with graph.write_transaction(LABEL) as tx:
            await tx.query(READ_UNKNOWN_TYPE, pid=PID)
        await graph.query(READ_KNOWN_KEY, pid=PID)

    assert work.statements == 3
    assert set(work.unknown_tokens) == {"work-count-probe:unknown-key", "work-count-probe:unknown-type"}, (
        f"exactly the two statements that read a token nobody wrote are named: {work.unknown_tokens}"
    )
    assert any(UNKNOWN_KEY in said for said in work.unknown_tokens["work-count-probe:unknown-key"])
    assert any(UNKNOWN_TYPE in said for said in work.unknown_tokens["work-count-probe:unknown-type"])
    assert str(work).endswith("unknown tokens in 2 statements, not judged in 0 writing statements"), str(work)

    async with graph.write_transaction(LABEL) as tx:
        await tx.query(f"MATCH (p:{LABEL} {{project_id: $pid}}) SET p.{UNKNOWN_KEY} = 1", pid=PID)
    async with graph.counting(PID) as again:
        rows = await graph.query(READ_UNKNOWN_KEY, pid=PID)

    assert rows == [{"v": 1}] * NODES
    assert again.unknown_tokens == {}, f"a key the store now holds is not unknown: {again.unknown_tokens}"
    assert str(again).endswith("unknown tokens in 0 statements, not judged in 0 writing statements"), (
        "the tail is printed at zero too"
    )


async def test_a_count_on_a_driver_that_mutes_the_planner_s_notifications_is_refused(
    graph: WorkCountingRepository,
    neo4j_container: Neo4jContainer,
) -> None:
    with patch("graph_service.repository.settings") as product_settings:
        product_settings.neo4j_uri = neo4j_container.get_connection_url()
        product_settings.neo4j_user = "neo4j"
        product_settings.neo4j_password = "password"
        product_settings.neo4j_max_connection_pool_size = 5
        product_settings.neo4j_connection_timeout = 30.0
        product_settings.neo4j_database = "neo4j"
        product = Neo4jRepository()
        await product.connect()
        try:
            driver = product._driver  # noqa: SLF001 — the product's driver is the subject
            assert driver is not None, "connect() builds the product's driver"
            on_the_product_s_driver = WorkCountingRepository(driver=driver)
            with pytest.raises(MutedNotificationsError, match=r"mutes the planner's notifications") as refused:
                async with on_the_product_s_driver.counting(PID):
                    pass
        finally:
            await product.close()

    assert "AsyncGraphDatabase.driver(url, auth=" in str(refused.value), "the refusal says how to build one"
    async with graph.counting(PID) as work:
        await graph.query("RETURN 1 AS one")
    assert work.statements == 1, "a bare driver delivers the notifications, and the count runs"


async def test_a_writing_statement_is_not_judged_rather_than_counted_as_naming_nothing(
    graph: WorkCountingRepository,
) -> None:
    await _world(graph)

    async with graph.counting(PID) as work:
        async with graph.write_transaction(LABEL) as tx:
            await tx.query(WRITE_READING_AN_UNKNOWN_KEY, pid=PID)
        await graph.query(READ_WHAT_THE_WRITE_READ, pid=PID)

    assert work.unjudged_writes == {"work-count-probe:write-reading-unknown"}, (
        f"the writing statement is the one not judged: {work.unjudged_writes}"
    )
    assert "work-count-probe:write-reading-unknown" not in work.unknown_tokens, (
        "a writing statement among the named ones would read as one whose every token is known"
    )
    assert any(READ_BY_A_WRITE in said for said in work.unknown_tokens["work-count-probe:read-what-the-write-read"]), (
        f"the key the write read was still unknown, and a reading statement says so: {work.unknown_tokens}"
    )
    assert "work-count-probe:read-what-the-write-read" not in work.unjudged_writes
    assert str(work).endswith("unknown tokens in 1 statements, not judged in 1 writing statements"), str(work)


async def test_a_count_holds_the_store_s_tokens_and_names_what_another_store_lacks(
    graph: WorkCountingRepository,
) -> None:
    await _world(graph)
    async with graph.counting(PID) as before:
        await graph.query(READ_KNOWN_KEY, pid=PID)

    async with graph.write_transaction(LABEL) as tx:
        await tx.query(
            f"MATCH (p:{LABEL} {{project_id: $pid}}) WITH p LIMIT 1 "
            f"SET p.{NEW_KEY} = 1 MERGE (p)-[:{NEW_TYPE}]->(p) CREATE (:{GONE_LABEL})",
            pid=PID,
        )
    async with graph.write_transaction(LABEL) as tx:
        await tx.query(f"MATCH ()-[s:{NEW_TYPE}]->() DELETE s")
        await tx.query(f"MATCH (g:{GONE_LABEL}) DELETE g")
    async with graph.counting(PID) as after:
        await graph.query(READ_KNOWN_KEY, pid=PID)

    assert after.tokens_beyond(before) == {
        "property keys": [NEW_KEY],
        "relationship types": [NEW_TYPE],
        "labels": [GONE_LABEL],
    }, "written between the counts, and the type and label kept as tokens after what carried them was deleted"
    assert before.tokens_beyond(after) == {}, "the earlier store holds nothing the later one lacks"
    held = after.store_tokens
    assert {LABEL, "Entity"} <= held.labels and "fqn" in held.property_keys, "the snapshot is the store's, whole"
    sizes = f"{len(held.property_keys)}/{len(held.relationship_types)}/{len(held.labels)}"
    assert f"store tokens {sizes}, unknown tokens in" in str(after), str(after)
