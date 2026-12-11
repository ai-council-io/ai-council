"""A statement that writes a node by ``fqn`` leaves that label's index behind (KR-29, amendment to ADR-195).

``Neo4jRepository.write_transaction(*labels)`` ensures ``idx_fqn_<label>`` before the transaction opens;
a bare ``repo.query`` ensures nothing, so its ``MERGE`` plans a ``NodeByLabelScan`` on a store that never
had the index. On a fresh Neo4j 5.26.30 (2026-11-02) that was the order kept for a line the graph has not
read, 8 store accesses, and the seed of the default rules, 56 on 25 nodes. The import of a rule or an entry
was the same shape, one template with its label left to ``.format``, found by the gate's second derivation.

What the gate in ``tests/unit/test_graph_service/test_every_written_label_is_declared_to_its_transaction.py``
reads off the source, this file sees on the store: the index is ONLINE after the write and a ``MERGE`` by
``fqn`` seeks. Dropping the index stands for a store that never had it: ``_indexed_labels`` starts empty
with each test's repository, and the schema is put back afterwards, because the container is shared.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Iterator, Mapping
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import conventions
from graph_service.domain.branches import order_overlay, upsert_branch
from graph_service.domain.conventions import import_convention, seed_default_conventions
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "29292929-2929-2929-2929-292929292929"
REPO = "28282828-2828-2828-2828-282828282828"

LABELS = ("OverlayDemand", "Convention", "KnowledgeEntry", "Branch")

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _index(label: str) -> str:
    return f"idx_fqn_{label.lower()}"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        had = await repo.query(
            "SHOW INDEXES YIELD name, createStatement WHERE name IN $names RETURN name, createStatement",
            names=[_index(label) for label in LABELS],
        )
        for row in had:
            await repo.query(f"DROP INDEX {row['name']} IF EXISTS")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            for row in had:
                await repo.query(f"DROP INDEX {row['name']} IF EXISTS")
                await repo.query(row["createStatement"])
            await repo.query("CALL db.awaitIndexes(300)")
            await driver.close()


async def _online_indexes(repo: Neo4jRepository) -> set[str]:
    await repo.query("CALL db.awaitIndexes(300)")
    rows = await repo.query("SHOW INDEXES YIELD name, state RETURN name, state")
    return {str(row["name"]) for row in rows if row["state"] == "ONLINE"}


def _operators(plan: Mapping[str, Any]) -> Iterator[str]:
    yield str(plan.get("operatorType", "")).split("@", 1)[0]
    for child in plan.get("children", ()):
        yield from _operators(child)


def _hits(plan: Mapping[str, Any]) -> int:
    return int(plan.get("dbHits", 0)) + sum(_hits(child) for child in plan.get("children", ()))


async def _a_merge_seeks(repo: Neo4jRepository, label: str) -> None:
    """A ``MERGE`` by ``fqn`` of ``label``, as a writer runs it, is planned by the index."""
    statement = f"PROFILE MERGE (n:{label} {{fqn: 'probe'}}) RETURN n"
    async with repo._get_session() as session:  # noqa: SLF001 — the summary is what a repository call drops
        summary = await (await session.run(cast("LiteralString", statement))).consume()
    assert summary.profile, "PROFILE returned no plan"
    operators = set(_operators(summary.profile))
    # Printed for the item's measurement (`pytest -s`): the plan is what is judged, not the number.
    print(f"KR-29 {label}: {sorted(operators)} db hits {_hits(summary.profile)}")  # noqa: T201
    assert "NodeByLabelScan" not in operators, operators
    assert "NodeIndexSeek" in operators, operators


class TestAFreshStoreIndexesWhatABareWriterUsedToWrite:
    async def test_an_order_kept_aside_leaves_its_index(self, graph: Neo4jRepository) -> None:
        assert _index("OverlayDemand") not in await _online_indexes(graph)

        order = await order_overlay(graph, project_id=PID, repo_id=REPO, name="pull/7")

        assert order.placed
        assert await graph.query("MATCH (d:OverlayDemand) RETURN d.name AS name") == [{"name": "pull/7"}]
        assert _index("OverlayDemand") in await _online_indexes(graph)
        await _a_merge_seeks(graph, "OverlayDemand")

    async def test_a_seed_leaves_its_index(self, graph: Neo4jRepository) -> None:
        assert _index("Convention") not in await _online_indexes(graph)

        seeded = await seed_default_conventions(graph, PID)

        assert seeded["created"] == seeded["total"] > 0
        assert _index("Convention") in await _online_indexes(graph)
        await _a_merge_seeks(graph, "Convention")

    async def test_an_imported_rule_leaves_its_index(self, graph: Neo4jRepository) -> None:
        assert _index("Convention") not in await _online_indexes(graph)

        imported = await import_convention(
            graph, project_id=PID, target_fqn=f"{PID}::convention/kr-29", source_fqn="src::convention/kr-29",
            name="kr-29", description="A rule that arrived in a bundle.", severity="must",
            category="architecture", binding_conditions=None, scope="project", author_ids=[],
        )

        assert imported["final_fqn"] == f"{PID}::convention/kr-29"
        assert _index("Convention") in await _online_indexes(graph)
        await _a_merge_seeks(graph, "Convention")

    async def test_an_imported_entry_leaves_its_index(self, graph: Neo4jRepository) -> None:
        assert _index("KnowledgeEntry") not in await _online_indexes(graph)

        imported = await import_knowledge(
            graph, project_id=PID, target_fqn=f"{PID}::knowledge/decision/kr-29",
            source_fqn="src::knowledge/decision/kr-29", entry_type="decision", title="KR-29",
            content="An entry that arrived in a bundle.", fmt="markdown", tags=[], affected_patterns=[],
            author_ids=[],
        )

        assert imported["final_fqn"] == f"{PID}::knowledge/decision/kr-29"
        assert _index("KnowledgeEntry") in await _online_indexes(graph)
        await _a_merge_seeks(graph, "KnowledgeEntry")

    async def test_a_write_that_always_named_its_label_leaves_its_index(self, graph: Neo4jRepository) -> None:
        """The positive control: this path never skipped it, so a red here is the fixture, not the writer."""
        assert _index("Branch") not in await _online_indexes(graph)

        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True)

        assert _index("Branch") in await _online_indexes(graph)
        await _a_merge_seeks(graph, "Branch")


def _fails_on_the_third_rule() -> Any:  # noqa: ANN401 — a patcher
    """A patch of `_seed_props` under which the third default cannot be built: two have already been written."""
    real = conventions._seed_props  # noqa: SLF001 — the failure has to land between two rules
    calls = 0

    def building(project_id: str, default: Any) -> dict[str, Any]:  # noqa: ANN401 — DefaultConvention
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("the third rule could not be built")
        return real(project_id, default)

    return patch.object(conventions, "_seed_props", side_effect=building)


class TestASeedIsOneThingPerProject:
    """A project seeded halfway is worse than one not seeded: the rules it does have read as the whole set,
    and a retirement after them could switch off a predecessor whose replacement never landed."""

    async def test_a_seed_that_fails_halfway_leaves_no_rule(self, graph: Neo4jRepository) -> None:
        with _fails_on_the_third_rule(), pytest.raises(RuntimeError, match="the third rule"):
            await seed_default_conventions(graph, PID)

        assert await graph.query("MATCH (c:Convention {project_id: $pid}) RETURN c.fqn", pid=PID) == []

    async def test_a_retry_after_the_failure_creates_the_whole_set(self, graph: Neo4jRepository) -> None:
        with _fails_on_the_third_rule(), pytest.raises(RuntimeError, match="the third rule"):
            await seed_default_conventions(graph, PID)

        seeded = await seed_default_conventions(graph, PID)

        rows = await graph.query("MATCH (c:Convention {project_id: $pid}) RETURN count(c) AS rules", pid=PID)
        assert seeded["created"] == seeded["total"] == rows[0]["rules"]


class TestACancelledWriteReadsAsCancelled:
    """KR-29 moved four writers from `repo.query` onto `write_transaction`, so its cancellation is theirs now.

    Cancelled mid-statement, the driver closes the transaction itself; a rollback on it raised
    `TransactionError: Transaction closed`, which replaced the cancellation. Live on 2026-11-05 11:00:48Z: an
    analysis worker replayed a deadlocked batch on a fresh channel, the sibling stream lost its connection, and
    grpclib logged "Failed to handle cancellation" over a request that had only been cancelled.
    """

    async def test_a_caller_that_gives_up_gets_its_own_cancellation_back(self, graph: Neo4jRepository) -> None:
        async def a_long_write() -> None:
            async with graph.write_transaction("Branch") as tx:
                await tx.query("UNWIND range(1, 2000000000) AS x RETURN count(x) AS n")

        with pytest.raises(TimeoutError):  # `asyncio.timeout` turns only a CancelledError into this
            async with asyncio.timeout(0.5):
                await a_long_write()

        assert await graph.query("RETURN 1 AS alive") == [{"alive": 1}]

    async def test_a_failed_statement_is_still_rolled_back(self, graph: Neo4jRepository) -> None:
        """The other side: an open transaction is rolled back, not merely abandoned."""
        with pytest.raises(RuntimeError, match="after the write"):
            async with graph.write_transaction("Branch") as tx:
                await tx.query("CREATE (b:Branch {fqn: 'kr-29-rolled-back'})")
                raise RuntimeError("after the write")

        assert await graph.query("MATCH (b:Branch {fqn: 'kr-29-rolled-back'}) RETURN b.fqn") == []
