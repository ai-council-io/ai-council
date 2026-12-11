"""A variable-length walk over a graph with many paths between two nodes visits each node once, never each path.

`visibility:reader-cutoffs` collected one map per PATH through the merge graph (`[:MERGED_INTO*0..]` bound
into a pattern Neo4j plans as `VarLengthExpand(All)`). Merges form a lattice — a line merged into two lines
that are both merged on — so paths multiply with every level: on the stand one reader of keycloak built
3.4 M maps, the whole 1.5 GB heap, at the top of every hour, and Neo4j refused every other statement
("Java heap space") until it dropped them (2026-12-03, `knowledge/note/bb308445f28d493292154cd6925dc111`).

Two holds:

- **the behaviour** — on a lattice of ``LEVELS`` diamonds a reader's cutoff row names each line merged in once
  per last hop: ``3 * LEVELS + 1`` arrivals, where the path walk gave ``2 ** (LEVELS + 1) - 1``;
- **the class** — every statement of graph-service with an unbounded or long variable-length walk is planned
  by Neo4j, and a walk that enumerates paths (`VarLengthExpand(All)`) is refused unless every relationship it
  crosses is a tree (one path per node) or the walk is bounded short (`BOUNDED_HOPS`). The population is
  derived from the package's module-level Cypher, so a new statement is judged without being named here.

What it does NOT see: Cypher built at call time from parts no module constant holds, and a walk over a tree
relationship that stops being one (a second `BRANCHED_FROM` per branch would make it a lattice too).
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import graph_service
import pytest
import pytest_asyncio
from graph_service.domain import visibility
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "77777777-7777-7777-7777-777777777777"
REPO = "88888888-8888-8888-8888-888888888888"
LEVELS = 12

#: Relationships whose graph is a tree: one parent each, so a walk has one path per node it reaches.
TREE_RELATIONSHIPS = frozenset({"CONTAINS", "DEFINES", "HAS_METHOD", "BRANCHED_FROM"})

#: A walk this short is bounded by its own length whatever the graph: `quality`'s blast radius, 3 hops.
BOUNDED_HOPS = 3

_WALK = re.compile(r"\[[A-Za-z_0-9]*:([A-Z_|]+)\*(\d*)(?:\.\.(\d*))?\]")


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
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


def _fqn(name: str) -> str:
    return f"{PID}::branch/{REPO}/{name}"


async def _lattice(graph: Neo4jRepository) -> None:
    """``main`` and a reader ``r`` cut from it; into ``main`` merges ``c<LEVELS>``, the foot of a lattice:
    each ``c<i>`` is merged into both ``p<i>`` and ``q<i>``, and both of those into ``c<i+1>``."""
    names = ["main", "r", *(f"c{i}" for i in range(LEVELS + 1)),
             *(f"{side}{i}" for i in range(LEVELS) for side in ("p", "q"))]
    await graph.query(
        "UNWIND $names AS name CREATE (:Branch:Entity {project_id: $pid, repo_id: $repo, name: name, "
        "fqn: $prefix + name, status: 'active', tip_sha: 't'})",
        names=names, pid=PID, repo=REPO, prefix=_fqn(""),
    )
    edges = [("r", "BRANCHED_FROM", "main"), (f"c{LEVELS}", "MERGED_INTO", "main")]
    for i in range(LEVELS):
        edges += [(f"c{i}", "MERGED_INTO", f"p{i}"), (f"c{i}", "MERGED_INTO", f"q{i}"),
                  (f"p{i}", "MERGED_INTO", f"c{i + 1}"), (f"q{i}", "MERGED_INTO", f"c{i + 1}")]
    for kind in ("BRANCHED_FROM", "MERGED_INTO"):
        await graph.query(
            "UNWIND $pairs AS pair MATCH (a:Branch {fqn: pair[0]}), (b:Branch {fqn: pair[1]}) "
            f"CREATE (a)-[:{kind}]->(b)",
            pairs=[[_fqn(a), _fqn(b)] for a, k, b in edges if k == kind],
        )


async def test_a_reader_s_cutoffs_name_each_merged_line_once_per_last_hop(graph: Neo4jRepository) -> None:
    await _lattice(graph)

    rows = await graph.query(
        visibility.READER_CUTOFFS, project_id=PID, repo_id=REPO, name="r",
        base_line="", base_seq=None, base_tip=False, base_unknown="",
    )

    main = next(row for row in rows if row["line"] == _fqn("main"))
    arrivals = [str(merge["fqn"]) for merge in main["merged"]]
    assert len(arrivals) == len(set(arrivals)) == 3 * LEVELS + 1, (
        f"{len(arrivals)} arrivals for {len(set(arrivals))} lines — one per path through the merges"
    )


def _statements() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for info in pkgutil.walk_packages(graph_service.__path__, "graph_service."):
        module = importlib.import_module(info.name)
        for name, value in vars(module).items():
            if name.isupper() and isinstance(value, str) and "MATCH" in value and _WALK.search(value):
                found.append((f"{info.name}.{name}", value))
    # A fragment is judged inside the statements that embed it (`_CUTOFF_ROW` in `READER_CUTOFFS`).
    return [(name, text) for name, text in found
            if not any(text != other and text in other for _, other in found)]


def _enumerating_walks(plan: Any) -> list[str]:  # noqa: ANN401 — the driver's plan is a dict tree
    own = [str(plan.get("args", {}).get("Details", ""))] if plan.get("operatorType", "").startswith(
        "VarLengthExpand(All)") else []
    return own + [walk for child in plan.get("children", []) for walk in _enumerating_walks(child)]


def _harmless(details: str) -> bool:
    """A path-enumerating walk is harmless over tree relationships only, or when it is short."""
    match = _WALK.search(details.replace(" ", ""))
    if match is None:
        return False
    kinds, low, high = set(match.group(1).split("|")), match.group(2), match.group(3)
    longest = low if high is None else high
    return kinds <= TREE_RELATIONSHIPS or (longest != "" and int(longest) <= BOUNDED_HOPS)


async def test_no_statement_walks_a_lattice_path_by_path(graph: Neo4jRepository) -> None:
    statements = _statements()
    names = {name for name, _ in statements}
    assert "graph_service.domain.visibility.READER_CUTOFFS" in names, "the population lost the statement it exists for"

    refused: dict[str, list[str]] = {}
    for name, cypher in statements:
        driver = graph._driver  # noqa: SLF001 — EXPLAIN plans without parameters through the driver itself
        assert driver is not None
        async with driver.session(database="neo4j") as session:
            # The statement is the module's own constant; prefixing it does not make it caller input.
            result = await session.run(cast(LiteralString, f"EXPLAIN {cypher}"))
            summary = await result.consume()
        walks = [walk for walk in _enumerating_walks(summary.plan or {}) if not _harmless(walk)]
        if walks:
            refused[name] = walks
    assert not refused, "walks that enumerate every path:\n" + "\n".join(
        f"{name}: {walks}" for name, walks in sorted(refused.items())
    )
