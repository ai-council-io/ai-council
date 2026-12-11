"""A calibration's fixtures drawn at ten times the largest measured base, on a real Neo4j (KC-2.36,
R-KR-42, R-KR-51, R-KR-10).

What grows, each from `tests/scale_profile.py`:

- the functions with a signature a base holds (keycloak 79 798; here 797 980), three in four of them test
  code as on ai_council (31 831 of 43 019) — the share that leaves the draw the fewest to take;
- the classes declaring three methods or more (keycloak 6 946; here 69 460), whose methods are among those
  functions;
- every other node of the project, which the project index the draw reads also holds (keycloak 139 794
  base nodes in all, measured 2026-10-16 on the local stand, read-only:
  ``MATCH (e:Entity) USING INDEX e:Entity(project_id) WHERE e.project_id = <keycloak> RETURN count(e)``;
  here 1 397 940).

`claim_review_fixtures.draw_fixtures` reads a sample of that pool — those whose fingerprint starts with
one hex digit, cut at `FUNCTION_SCAN` and `CLASS_SCAN` — never the pool itself. The property held: the
set gets every fixture it asks for, each read hands back no more rows than its bound, and the draw
finishes inside `DEADLINE_S`. A draw that reads the pool whole, or misses its share, is red here. The
timing prints with ``-s``.

What it does not hold: a base with few declarations among many other nodes, where the sample comes short
and the draw reads the project index twice (`_sample` falls back to the whole pool) — bounded by the same
`LIMIT`, but its cost is the index's length, not the sample's.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_review_fixtures import (
    CLASS_SCAN,
    CLASSES_CYPHER,
    FIXTURE_GROWN_MAX,
    FIXTURE_HOLDS_MAX,
    FIXTURE_OUTDATED_MAX,
    FUNCTION_SCAN,
    FUNCTIONS_CYPHER,
    draw_fixtures,
)
from graph_service.domain.claim_review_queue import (
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import (
    FIXTURE_CLASSES_LARGEST,
    FIXTURE_FUNCTIONS_LARGEST,
    FIXTURE_PRODUCT_CODE_EVERY,
    FIXTURE_PROJECT_NODES_LARGEST,
    HEADROOM,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "efefefef-1111-2222-3333-444444444444"
REPO = "efefefef-5555-6666-7777-888888888888"
FUNCTIONS = HEADROOM * FIXTURE_FUNCTIONS_LARGEST
CLASSES = HEADROOM * FIXTURE_CLASSES_LARGEST
METHODS_EACH = 3
#: Functions that are not methods of the classes above.
LOOSE = FUNCTIONS - CLASSES * METHODS_EACH
OTHER_NODES = HEADROOM * FIXTURE_PROJECT_NODES_LARGEST - FUNCTIONS - CLASSES
PRODUCT_EVERY = FIXTURE_PRODUCT_CODE_EVERY
#: Nodes written per statement — the world is built in pieces a test container's heap holds.
BATCH = 50_000
HEX = "0123456789abcdef"
#: Seconds for one draw. A deadline: a draw that does not finish inside it is red.
DEADLINE_S = 30

pytestmark = [
    pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42", "R-KR-51", "R-KR-10"),
]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await _clear(repo)
        try:
            # The draw reads the project index the product creates at start.
            await repo._ensure_indexes()  # noqa: SLF001
            yield repo
        finally:
            await _clear(repo)
            await repo.close()


async def _clear(repo: Neo4jRepository) -> None:
    """A million nodes do not go in one transaction: deleted in pieces, as the purge deletes them."""
    while (await repo.query(
        "MATCH (n) WITH n LIMIT $batch DETACH DELETE n RETURN count(n) AS n", batch=BATCH,
    ))[0]["n"]:
        pass


async def _world(repo: Neo4jRepository) -> None:
    await upsert_branch(repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                        tip_sha="c-main")
    # Fingerprints spread over the hex digits as the parser's hashes are — product code and tests alike,
    # so a one-digit prefix is a sixteenth of what the draw may take.
    for start in range(0, LOOSE, BATCH):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (f:Function:Entity:BaseEntity {fqn: $pid + '::python_function/m' + toString(i / 100) + '.f' "
            "  + toString(i), project_id: $pid, name: 'f' + toString(i), file_path: 'repo/m' + toString(i / 100) "
            "  + '.py', language: 'python', ast_fingerprint: substring($hex, (i / $every) % 16, 1) + toString(i), "
            "  signature: 'def f' + toString(i) + '(value: int, other: str) -> int', "
            "  is_test: CASE WHEN i % $every = 0 THEN 'false' ELSE 'true' END})",
            start=start, end=min(start + BATCH, LOOSE), pid=PID, every=PRODUCT_EVERY, hex=HEX,
        )
    for start in range(0, CLASSES, BATCH // METHODS_EACH):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (c:Class:Entity:BaseEntity {fqn: $pid + '::python_class/k' + toString(i), project_id: $pid, "
            "  name: 'K' + toString(i), file_path: 'repo/k' + toString(i) + '.py', language: 'python', "
            "  ast_fingerprint: substring($hex, (i / $every) % 16, 1) + 'k' + toString(i), "
            "  methods_count: toString($each), "
            "  is_test: CASE WHEN i % $every = 0 THEN 'false' ELSE 'true' END}) "
            "WITH c, i UNWIND range(0, $each - 1) AS j "
            "CREATE (c)-[:HAS_METHOD]->(:Function:Entity:BaseEntity {fqn: c.fqn + '.m' + toString(j), "
            "  project_id: $pid, name: 'm' + toString(j), file_path: c.file_path, language: 'python', "
            "  start_line: toString(j), "
            "  ast_fingerprint: substring($hex, (i / $every + j) % 16, 1) + 'm' + toString(i), "
            "  signature: 'def m' + toString(j) + '(self, value: int) -> None', is_test: c.is_test})",
            start=start, end=min(start + BATCH // METHODS_EACH, CLASSES), pid=PID, each=METHODS_EACH,
            every=PRODUCT_EVERY, hex=HEX,
        )
    for start in range(0, OTHER_NODES, BATCH):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (:File:Entity:BaseEntity {fqn: $pid + '::file/repo/x' + toString(i), project_id: $pid, "
            "  ast_fingerprint: substring($hex, i % 16, 1) + 'x' + toString(i)})",
            start=start, end=min(start + BATCH, OTHER_NODES), pid=PID, hex=HEX,
        )


async def test_a_draw_over_ten_times_the_largest_pool_reads_a_bounded_sample(graph: Neo4jRepository) -> None:
    await _world(graph)
    [row] = await graph.query(
        "MATCH (e:Entity) USING INDEX e:Entity(project_id) WHERE e.project_id = $pid "
        "RETURN count(e) AS nodes, sum(CASE WHEN e:Function THEN 1 ELSE 0 END) AS functions",
        pid=PID,
    )
    assert row["functions"] == FUNCTIONS and row["nodes"] >= HEADROOM * FIXTURE_PROJECT_NODES_LARGEST, row
    reads: dict[str, list[int]] = {FUNCTIONS_CYPHER: [], CLASSES_CYPHER: []}
    real_query = graph.query

    async def counting(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        rows = await real_query(cypher, **params)
        if cypher in reads:
            reads[cypher].append(len(rows))
        return rows

    graph.query = counting  # type: ignore[method-assign]
    started = time.monotonic()
    try:
        drawn = await asyncio.wait_for(draw_fixtures(graph, PID, "20261016T080000000000Z"), timeout=DEADLINE_S)
    finally:
        graph.query = real_query  # type: ignore[method-assign]
    took = time.monotonic() - started
    kinds = Counter(f.kind for f in drawn.fixtures)
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nnodes {row['nodes']}, functions {FUNCTIONS}, classes {CLASSES}: draw {took:.1f} s, "
        f"reads {reads[FUNCTIONS_CYPHER]} functions / {reads[CLASSES_CYPHER]} classes, {dict(kinds)}",
    )

    assert kinds == {
        PROBE_FIXTURE_HOLDS: FIXTURE_HOLDS_MAX, PROBE_FIXTURE_OUTDATED: FIXTURE_OUTDATED_MAX,
        PROBE_FIXTURE_GROWN: FIXTURE_GROWN_MAX,
    }, "the set did not get the fixtures it asks for"
    assert reads[FUNCTIONS_CYPHER] == [FUNCTION_SCAN], "the functions were read past their bound, or twice"
    assert reads[CLASSES_CYPHER] == [CLASS_SCAN], "the classes were read past their bound, or twice"
    [tests] = await graph.query(
        "UNWIND $fqns AS fqn MATCH (n {fqn: fqn}) WHERE n.is_test = 'true' RETURN count(n) AS n",
        fqns=[fqn for f in drawn.fixtures for fqn in f.bound],
    )
    assert tests["n"] == 0, "a fixture states test code"
