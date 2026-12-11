"""Naming `:Entity` on a lookup by fqn changes how the graph is walked, and nothing it returns.

WHAT THIS DOES NOT DO: it checks answers on a graph whose shape this file chose — a class a file
defines, a method under it, a module no file defines, a caller in another file, and the same fqn
in a second project with a caller of its own — so it pins that these answers survive the rewrite,
not that they are complete for every graph an analysis writes.

## Why the rewrite should change nothing, and why that is still checked

Every node the product writes carries `:Entity`: `Neo4jRepository` stamps it on write and migrates
any node without it at startup, and on production 2026-09-15 no node with an fqn lacked it among
1 235 800 (`MATCH (n) WHERE n.fqn IS NOT NULL AND NOT n:Entity RETURN count(n)` -> 0). So the label
narrows nothing; what it changes is the plan, from a scan to an index seek
(`test_no_lookup_by_fqn_scans_the_graph_neo4j.py`). This file is the other half of that claim:
the same questions, the same answers, including the one a careless rewrite loses first — the
second project's twin must never leak into the first project's answer.
"""

from __future__ import annotations

from graph_service.domain import dependencies, graph_view, paths, search, tree
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)

P = "pp"
Q = "pq"
CLASS = f"{P}::python_class/a.C"
METHOD = f"{P}::python_function/a.C.m"
MODULE = f"{P}::python_module/a"
CALLER = f"{P}::python_class/b.D"


async def _seed(repo: Neo4jRepository) -> None:
    # Classes and functions carry `file_path`, as L3 writes every one of them (all 1 089 494 a :File
    # defines on the stand, 2026-11-18, knowledge/note/bd3dc00b2d1341dd9682f7944cf24f83): a reader
    # names a node's file by it, so a node planted without one is a shape no analysis produces.
    await repo.query(
        "CREATE (fa:Entity:File {fqn: $pp + '::file/a.py', project_id: $pp, path: 'a.py', name: 'a.py'}) "
        "CREATE (fb:Entity:File {fqn: $pp + '::file/b.py', project_id: $pp, path: 'b.py', name: 'b.py'}) "
        "CREATE (c:Entity:Class {fqn: $c, project_id: $pp, name: 'C', start_line: '3', file_path: 'a.py'}) "
        "CREATE (m:Entity:Function {fqn: $m, project_id: $pp, name: 'm', file_path: 'a.py'}) "
        "CREATE (:Entity:PythonModule {fqn: $mod, project_id: $pp, name: 'a'}) "
        "CREATE (d:Entity:Class {fqn: $d, project_id: $pp, name: 'D', start_line: '7', file_path: 'b.py'}) "
        "CREATE (fa)-[:DEFINES]->(c), (c)-[:HAS_METHOD]->(m), (fb)-[:DEFINES]->(d), (d)-[:CALLS]->(c) "
        # The same fqn in another project, defined elsewhere and called by something else.
        "CREATE (fq:Entity:File {fqn: $pq + '::file/other.py', project_id: $pq, path: 'other.py'}) "
        "CREATE (cq:Entity:Class {fqn: $c, project_id: $pq, name: 'C', file_path: 'other.py'}) "
        "CREATE (eq:Entity:Class {fqn: $pq + '::python_class/e.E', project_id: $pq, name: 'E', file_path: 'e.py'}) "
        "CREATE (fq)-[:DEFINES]->(cq), (eq)-[:CALLS]->(cq)",
        pp=P, pq=Q, c=CLASS, m=METHOD, mod=MODULE, d=CALLER,
    )


async def test_files_resolve_per_fqn_through_the_class_for_a_method(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo)
    out = await search.resolve_entity_files(
        graph_repo, P, [CLASS, METHOD, MODULE, f"{P}::python_class/missing"],
    )
    assert out == {"files": {CLASS: "a.py", METHOD: "a.py"}}


async def test_usages_reach_the_caller_in_this_project_only(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)
    out = await search.find_usages(graph_repo, P, CLASS)
    assert [(u["fqn"], u["edge_type"], u["file_path"]) for u in out["usages"]] == [
        (CALLER, "CALLS", "b.py"),
    ]


async def test_entity_detail_sees_callers_callees_and_methods(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)
    detail = await tree.get_entity_detail(graph_repo, P, CLASS)
    assert [row["fqn"] for row in detail["incoming"]] == [CALLER]
    assert [row["fqn"] for row in detail["methods"]] == [METHOD]
    caller = await tree.get_entity_detail(graph_repo, P, CALLER)
    assert [row["fqn"] for row in caller["outgoing"]] == [CLASS]
    assert await tree.get_entity_detail(graph_repo, "no-such-project", CLASS) == {}


async def test_impact_finds_dependents_through_the_edge_kind_the_entity_has(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)
    impact = await dependencies.get_impact(graph_repo, P, CLASS)
    assert impact["target_name"] == "C"
    assert impact["edge_kinds"] == "CALLS|INHERITS|USES_TYPE|IMPLEMENTS"
    assert [row["fqn"] for row in impact["dependents"]] == [CALLER]
    assert impact["dependencies"] == []
    assert impact["transitive_dependents_count"] == 1


async def test_graph_view_centres_on_the_entity_with_and_without_edges(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)
    focused = await graph_view.get_project_graph(
        graph_repo, P, level="class", depth=1, start_fqn=CLASS, include_tests=True,
    )
    assert {node["fqn"] for node in focused["nodes"]} == {CLASS, CALLER}
    lonely = await graph_view.get_project_graph(
        graph_repo, P, level="module", depth=1, start_fqn=MODULE, include_tests=True,
    )
    assert [node["fqn"] for node in lonely["nodes"]] == [MODULE]


async def test_a_path_is_found_between_two_entities_of_this_project(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)
    out = await paths.find_path(graph_repo, P, from_fqn=CALLER, to_fqn=CLASS)
    assert out["found"] is True
    assert out["length"] == 1
