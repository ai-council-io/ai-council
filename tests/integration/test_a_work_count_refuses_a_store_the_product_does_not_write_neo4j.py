"""The work counter measures only a store the product could have written (KR-24, ADR-195).

A count of store accesses is the count of the plan a statement ran on, and the plan follows the
schema. Every node type the product writes reaches Neo4j with its fqn index: the write path ensures
it (`Neo4jRepository._ensure_label_index`, from `write_transaction`, `upsert_node`, `batch_upsert`).
A test world written with bare Cypher skips that path, so whether the index exists depended on which
test files ran before it — and a pass of the ten-times sweep world cost 38 476 717 accesses in a run
of its own against about 356 000 after other files (2026-10-28, defect `2d1be416`). Both numbers were
counted honestly; the first one measured a schema the product never runs on.

So `WorkCountingRepository.counting(project_id)` refuses to count a world one of whose node types has
no fqn index, and names the type. The rule, and what each test here holds:

- the world is the nodes of one project carrying an fqn — another project's leftovers in a shared
  container never refuse it (the third test, with its positive control);
- a node's TYPE is judged (`graph_labels.specific_label`), never its markers: `:BaseEntity` and the
  other markers are set beside the type and carry no fqn index of their own, on the stand as here
  (the second test asserts that absence first, so passing it means something);
- the counter creates nothing: it refuses, and the world is built through the write path instead.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import MissingLabelIndexError, WorkCountingRepository, fqn_index

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "eeeeeeee-1111-2222-3333-444444444444"
OTHER = "ffffffff-1111-2222-3333-444444444444"
#: Labels of this test's own: their indexes are dropped and made here, so no neighbour in a shared
#: container ever measures on a schema this test changed.
LABEL = "WorkCountProbe"
INDEXED = "WorkCountProbeIndexed"
NODES = 10


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        for label in (LABEL, INDEXED):
            await repo.query(f"DROP INDEX {fqn_index(label)} IF EXISTS")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _write(label: str) -> str:
    """``NODES`` nodes of ``label`` for a project, carrying the markers every base-graph node carries."""
    return (
        f"UNWIND range(1, $n) AS i MERGE (p:{label} {{fqn: $pid + '::probe/' + toString(i)}}) "
        "SET p:Entity, p:BaseEntity, p.project_id = $pid"
    )


def _count(label: str) -> str:
    return f"MATCH (p:{label} {{project_id: $pid}}) RETURN count(p) AS n"


async def _through_the_write_path(repo: WorkCountingRepository, label: str, project_id: str) -> None:
    async with repo.write_transaction(label) as tx:
        await tx.query(_write(label), n=NODES, pid=project_id)


async def _index_names(repo: WorkCountingRepository) -> set[str]:
    return {row["name"] for row in await repo.query("SHOW INDEXES YIELD name RETURN name")}


async def test_a_world_whose_node_type_has_no_fqn_index_is_refused_by_name(graph: WorkCountingRepository) -> None:
    await graph.query(_write(LABEL), n=NODES, pid=PID)
    counted = []

    with pytest.raises(MissingLabelIndexError, match=rf"creates for {LABEL}\b") as refused:
        async with graph.counting(PID) as work:
            counted.append(work)

    assert counted == [], "nothing is counted on a store the product never writes"
    assert f"write_transaction({LABEL})" in str(refused.value), "the refusal says how to build the world"
    assert fqn_index(LABEL) not in await _index_names(graph), "the counter creates no index of its own"


async def test_the_same_world_written_through_the_write_path_is_counted(graph: WorkCountingRepository) -> None:
    await _through_the_write_path(graph, LABEL, PID)
    assert fqn_index("BaseEntity") not in await _index_names(graph), (
        "the world's nodes carry a marker with no fqn index, as on the stand — what makes passing mean something"
    )

    async with graph.counting(PID) as work:
        rows = await graph.query(_count(LABEL), pid=PID)

    assert rows == [{"n": NODES}]
    assert work.statements == 1


async def test_another_project_s_unindexed_nodes_do_not_refuse_this_world(graph: WorkCountingRepository) -> None:
    await graph.query(_write(LABEL), n=NODES, pid=OTHER)
    await _through_the_write_path(graph, INDEXED, PID)

    async with graph.counting(PID) as work:
        await graph.query(_count(INDEXED), pid=PID)

    assert work.statements == 1
    with pytest.raises(MissingLabelIndexError, match=LABEL):
        async with graph.counting(OTHER):
            pass
