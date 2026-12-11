"""rag-service's cycle and smell reads find the project's nodes by its index (2026-10-24).

WHAT THIS DOES NOT DO, first. It reads the plan a seeded store gives, so it says where each read
STARTS, not what it costs: the cycle read still walks every path of up to six hops from each of the
project's nodes, and no index removes that (98 M db hits on keycloak). And it covers these three
reads by name — the population gates for the rest are
`tests/integration/test_no_lookup_by_project_scans_the_graph_neo4j.py` and
`tests/unit/test_architecture/test_a_project_scoped_problem_read_seeks_its_project.py`.

Why by name: the scan gate passed the cycle read as it was, `(a {project_id: $project_id})`,
because on its seeded store the planner started from the few `DEPENDS_ON` edges. On the stand
(2026-10-24, 6.4 M nodes) the same text planned as an AllNodesScan: keycloak's cycle read took
46.6 s and 104.6 M db hits, through `Entity(project_id)` 25.6 s. The two smell reads anchored on
`:ArchSmell`, which has no project index, and read every smell of the store (348 137) to find one
project's. A pinned seek is the property no store's statistics can move, so that is what is read.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any, LiteralString, cast

import pytest
import pytest_asyncio
from neo4j import AsyncDriver, AsyncGraphDatabase
from rag_service import grpc_server
from testcontainers.community.neo4j import Neo4jContainer

PID = "55555555-5555-5555-5555-555555555555"


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    await neo4j.execute_query("MATCH (n) DETACH DELETE n")
    # A project with a dependency cycle and a smell on one of its packages, and another project
    # beside it — enough for every clause to have something to plan against.
    await neo4j.execute_query(
        "UNWIND [$pid, 'other'] AS pid "
        "CREATE (a:JavaPackage:Entity {project_id: pid, fqn: pid + '::java_package/a'}) "
        "CREATE (b:JavaPackage:Entity {project_id: pid, fqn: pid + '::java_package/b'}) "
        "CREATE (a)-[:DEPENDS_ON]->(b)-[:DEPENDS_ON]->(a) "
        "CREATE (s:ArchSmell:Finding:Entity {project_id: pid, fqn: pid + '::smell/cycle-a', "
        "smell_type: 'cyclic_dependency', severity: 'high'})-[:DETECTED_IN]->(a)",
        pid=PID,
    )
    try:
        yield neo4j
    finally:
        await neo4j.execute_query("MATCH (n) DETACH DELETE n")
        await neo4j.close()


def _operators(plan: dict[str, Any] | None) -> list[str]:
    if not plan:
        return []
    details = str((plan.get("args") or {}).get("Details", ""))
    return [f"{str(plan['operatorType']).split('@')[0]} {details}", *(
        op for child in plan.get("children", []) for op in _operators(child)
    )]


@pytest.mark.parametrize(
    ("cypher", "anchor"),
    [
        ("FIND_CYCLES_CYPHER", "a:Entity(project_id)"),
        ("SMELLS_WITH_CONTEXT_CYPHER", "s:Entity(project_id)"),
        ("SMELL_NEIGHBORS_CYPHER", "s:Entity(project_id, fqn)"),
    ],
)
async def test_each_read_starts_from_a_seek_of_the_project_s_index(
    driver: AsyncDriver, cypher: str, anchor: str,
) -> None:
    plan = await driver.execute_query(
        cast("LiteralString", "EXPLAIN " + getattr(grpc_server, cypher)),
        project_id=PID, smell_fqns=[f"{PID}::smell/cycle-a"],
    )
    operators = _operators(plan.summary.plan)
    assert any(op.startswith("NodeIndexSeek ") and f"INDEX {anchor} " in op for op in operators), (
        f"{cypher} does not start from a seek of {anchor}:\n  " + "\n  ".join(operators)
    )
    assert not any(op.startswith(("AllNodesScan", "NodeByLabelScan")) for op in operators), (
        f"{cypher} scans:\n  " + "\n  ".join(operators)
    )


async def test_the_cycle_read_finds_the_project_s_cycle_and_no_other(driver: AsyncDriver) -> None:
    """The control: a read that seeks and finds nothing would satisfy the plan test above."""
    result = await driver.execute_query(cast("LiteralString", grpc_server.FIND_CYCLES_CYPHER), project_id=PID)
    cycles = [record["cycle"] for record in result.records]
    assert cycles, "the project's cycle is found"
    assert all(fqn.startswith(PID) for cycle in cycles for fqn in cycle), cycles
