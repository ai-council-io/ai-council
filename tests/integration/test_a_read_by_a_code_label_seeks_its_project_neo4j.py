"""A read by a code label finds its project's nodes of that label, not every node of the label.

WHAT THIS DOES NOT DO, first. Its population is the two builders that write a code label a caller
chose into the query — the search (`_build_search_cypher`, the `label` of `search_code` and the Code
screen) and the whole-project graph (`_project_graph_cypher`, the Explorer page's level). It judges
their plans and one answer of each. It does not bound what such a read costs inside its own project,
and it says nothing about the other single-label reads the project-scan gate lets through by its
boundary (`test_no_lookup_by_project_scans_the_graph_neo4j.py`, ADR-117 "What this does NOT do"). A
label small across the store may still be scanned BESIDE the project's seek — the planner joins the
two when the label is the cheaper side, which bounds the scan by the seek it is joined to; only a
large label is held to no scan at all, and "large" here is this seeded store's, not production's.

## Why it exists — measured on the local stand, 2026-11-19

`GET /api/v1/projects/{id}/search?q=get_entity_context&label=Function` answered in 42-71 s; the
same search without the label in 4-10 s (`knowledge/note/a517d71ff0434151af5df6c46c42b417`). The
builder wrote the label into the pattern, `MATCH (n:Function) WHERE n.project_id = $pid`, and a
label has no index on `project_id`: the store's only one is `Entity(project_id)`
(`project_scope_match`). PROFILE on the stand, 4 641 425 `:Function` nodes over every project:

    search     MATCH (n:Function) WHERE n.project_id = $pid ...      NodeByLabelScan  9 387 989 db hits
               MATCH (n:Entity) USING INDEX n:Entity(project_id) ... NodeIndexSeek      439 791 db hits
    graph      MATCH (a)-[r:IMPORTS|CALLS|INHERITS]->(b)
                 WHERE a.project_id = $pid AND (a:Class)             NodeByLabelScan  1 407 828 db hits  21 s
               the same from Entity(project_id)                      NodeIndexSeek      365 784 db hits  2.6 s

The same rows either way. The project-scan gate planned both builders and passed them: a scan of
ONE label narrowed by project is its documented boundary.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable
from typing import Any

from graph_service.domain import graph_view, search
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    _plan_lines,
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)

PID = "proj-read-by-label"
#: Other projects of the same install — what a scan of a label reads besides this project's nodes.
#: Many small ones, as the project-scan gate seeds (`_VOLUME_PROJECTS`): it is the NUMBER of projects
#: that makes one label outgrow one project, as on the stand.
_NEIGHBOURS = tuple(f"proj-neighbour-{i}" for i in range(60))

#: Nodes per neighbour. Each code label holds 8-22 times more nodes across the store than an
#: average project holds in all (~210), as on the stand (4.6 M functions, 37 times a project of
#: ~126 k): a scan of one of them is the defect. Table holds fewer than one project on purpose — the
#: planner may then join the project's seek with a scan of it, and rightly, as the scan is cheaper.
_PER_NEIGHBOUR = {"Function": 80, "Class": 60, "CodeModule": 40, "CodePackage": 30, "Table": 1}
_SMALL_LABEL = "Table"

#: The edges each level of the project graph reads, seeded between a neighbour's nodes of that
#: level so the planner has the relationships an install has to weigh against the seek.
_EDGES_BY_LABEL = {
    label: graph_view.LEVEL_TO_EDGES[level]
    for level, labels in graph_view.LEVEL_TO_LABEL.items() for label in labels
}

_SCAN_OPERATORS = ("AllNodesScan", "NodeByLabelScan", "UnionNodeByLabelsScan",
                   "SubtractionNodeByLabelsScan", "IntersectionNodeByLabelsScan")


async def _seed(repo: Neo4jRepository) -> None:
    """An install: this project's few nodes beside many nodes of the same labels in other projects.

    The neighbours carry names like ours, so an answer read off the label alone — every project's
    `needs_restock` — differs from the right one.
    """
    for label, per_project in _PER_NEIGHBOUR.items():
        await repo.query(
            f"UNWIND $pids AS pid UNWIND range(0, {per_project - 1}) AS i "
            f"CREATE (:Entity:{label} {{fqn: pid + '::{label.lower()}/r.m.x' + toString(i), "
            "project_id: pid, name: CASE WHEN i = 0 THEN 'needs_restock' ELSE 'x' + toString(i) END})",
            pids=list(_NEIGHBOURS),
        )
        await repo._ensure_label_index(label)  # noqa: SLF001 — what the write path creates
    await repo.query("CALL db.awaitIndexes(60000)")
    for label, edges in _EDGES_BY_LABEL.items():
        for edge in edges:
            # Each neighbour node calls / imports / depends on the next one of its project.
            await repo.query(
                f"MATCH (a:{label}) WHERE a.project_id IN $pids "
                f"WITH a, a.project_id + '::{label.lower()}/r.m.x' "
                "+ toString(toInteger(split(a.fqn, '.x')[1]) + 1) AS next "
                f"MATCH (b:{label} {{fqn: next}}) CREATE (a)-[:{edge}]->(b)",
                pids=list(_NEIGHBOURS),
            )
    for label, name in (("Function", "needs_restock"), ("Function", "ship"),
                        ("Class", "needs_restock"), ("Table", "orders")):
        await repo.query(
            f"CREATE (:Entity:{label} {{fqn: $fqn, project_id: $pid, name: $name}})",
            fqn=f"{PID}::{label.lower()}/r.{name}", pid=PID, name=name,
        )
    await repo.query(
        "MATCH (a:Function {fqn: $a}), (b:Function {fqn: $b}) CREATE (a)-[:CALLS]->(b)",
        a=f"{PID}::function/r.ship", b=f"{PID}::function/r.needs_restock",
    )
    await repo.query("CALL db.prepareForReplanning()")


def _how_found(plan: dict[str, Any], var: str) -> list[tuple[str, str]]:
    """Every leaf operator that produces ``var``, as (operator, details)."""
    found: list[tuple[str, str]] = []
    for child in plan.get("children") or []:
        found.extend(_how_found(child, var))
    operator = str(plan.get("operatorType", "")).split("@", 1)[0]
    details = " ".join(str((plan.get("args") or {}).get("Details", "")).split())
    if (operator.endswith(("Scan", "Seek")) and details.startswith(f"{var}:")) or (
        operator.endswith("Seek") and f" {var}:" in f" {details}"
    ):
        found.append((operator, details))
    return found


def _search_shapes(labels: Iterable[str]) -> list[tuple[str, str]]:
    """Every shape the search takes over ``labels``: a term, several terms, none; a filter or none."""
    filters: tuple[dict[str, str] | None, ...] = (None, {"framework": "spring"})
    return [
        (f"search label={label!r} query={query!r} filters={flt!r}",
         search._build_search_cypher(query, label, flt)[0])  # noqa: SLF001
        for label, query, flt in itertools.product(labels, ("", "needs_restock", "orders table"), filters)
    ]


def _graph_shapes(labels: Iterable[str]) -> list[tuple[str, str]]:
    """The project graph at every level whose label is in ``labels``, with tests and without."""
    wanted = set(labels)
    return [
        (f"project graph level={level!r} include_tests={tests}",
         graph_view._project_graph_cypher(level, tests))  # noqa: SLF001
        for level, level_labels in graph_view.LEVEL_TO_LABEL.items() if wanted & set(level_labels)
        for tests in (True, False)
    ]


#: (variable the builder narrows by project, shapes over the given labels) per builder.
_BUILDERS: tuple[tuple[str, Callable[[Iterable[str]], list[tuple[str, str]]]], ...] = (
    ("n", lambda labels: _search_shapes(("", *labels))),
    ("a", _graph_shapes),
)


async def _refusals(
    repo: Neo4jRepository, labels: tuple[str, ...], *, scan_allowed_beside_the_seek: bool,
) -> list[str]:
    """Each shape over ``labels`` whose node is not found through `Entity(project_id)`."""
    refusals: list[str] = []
    for var, shapes in _BUILDERS:
        for name, cypher in shapes(labels):
            plan = await repo.explain(cypher, {})
            sources = _how_found(plan, var)
            seeks = [d for op, d in sources if op == "NodeIndexSeek" and f"{var}:Entity(project_id)" in d]
            scans = [f"{op} {d}" for op, d in sources if op in _SCAN_OPERATORS]
            if not seeks or (scans and not scan_allowed_beside_the_seek):
                refusals.append(
                    f"{name}: {var} found by {sources}\n        " + "\n        ".join(_plan_lines(plan)),
                )
    return refusals


async def test_a_read_by_a_large_code_label_never_scans_it(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo)
    large = tuple(label for label in _PER_NEIGHBOUR if label != _SMALL_LABEL)
    refusals = await _refusals(graph_repo, large, scan_allowed_beside_the_seek=False)
    assert not refusals, (
        "a read reads every node of its label in every project — a label has no index on "
        "project_id, only Entity(project_id) does:\n" + "\n".join(refusals)
    )


async def test_a_read_by_a_small_label_still_starts_from_the_project(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    """The boundary, pinned: a label small across the store may be joined in, never read alone."""
    await _seed(graph_repo)
    refusals = await _refusals(graph_repo, (_SMALL_LABEL,), scan_allowed_beside_the_seek=True)
    assert not refusals, (
        "a read by a label is not found through the project's index at all:\n" + "\n".join(refusals)
    )


async def test_a_label_search_answers_its_project_s_nodes_of_that_label(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo)

    found = await search.search_entities(graph_repo, PID, "needs_restock", label="Function")
    assert [row["fqn"] for row in found["results"]] == [f"{PID}::function/r.needs_restock"], (
        "only this project's Function: not its Class of the same name, not a neighbour's function"
    )

    browsed = await search.search_entities(graph_repo, PID, "", label="Function", limit=50)
    assert sorted(row["name"] for row in browsed["results"]) == ["needs_restock", "ship"]

    # The control: without the label the same term finds both of this project's entities.
    unlabelled = await search.search_entities(graph_repo, PID, "needs_restock")
    assert sorted(row["node_type"] for row in unlabelled["results"]) == ["Class", "Function"]


async def test_search_total_counts_the_same_matches_before_the_page_limit(
    graph_repo: Neo4jRepository,  # noqa: F811 — imported fixture
) -> None:
    await graph_repo.query(
        "UNWIND $nodes AS node CREATE (n:Entity:Endpoint) SET n = node",
        nodes=[
            {"project_id": pid, "fqn": f"{pid}::endpoint/service.{name}",
             "name": name, "endpoint_type": kind}
            for pid, name, kind in (
                (PID, "stock", "grpc_rpc"), (PID, "stock_more", "grpc_rpc"),
                (PID, "service", "grpc_rpc"), (PID, "stock_http", "rest"),
                ("other", "stock", "grpc_rpc"),
            )
        ],
    )
    filters = {"endpoint_type": "grpc_rpc"}
    for query, expected in (("", ["service", "stock", "stock_more"]),
                            ("stock", ["stock", "stock_more"]), ("absent", [])):
        for limit in (1, 50):
            page = await search.search_entities(graph_repo, PID, query, limit, "Endpoint", filters)
            assert page["total"] == len(expected), (query, limit, page)
            assert [row["name"] for row in page["results"]] == expected[:limit]


async def test_the_project_graph_answers_its_project_s_edges_only(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo)
    graph = await graph_view.get_project_graph(graph_repo, PID, level="function")
    assert {(e["source"], e["target"]) for e in graph["edges"]} == {
        (f"{PID}::function/r.ship", f"{PID}::function/r.needs_restock"),
    }, "this project's one call, and none of the neighbours'"
