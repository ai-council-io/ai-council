"""The project-scoped reads that learned to use an index answer exactly what they answered before.

WHAT THIS DOES NOT DO, first. It checks the answers on a store the product's own writer filled —
`upsert_node` / `create_edge`, which put `:Entity` on every node — so it proves the rewrite is
equivalent for nodes written that way and says nothing about a node some future writer creates
without the marker. That case is `ai_council_shared.graph_labels.ENTITY_MARKER`'s to guard (the
writers and graph-service's startup migration), and the store-wide probe that established it on
the live graph is quoted in `test_no_lookup_by_project_scans_the_graph_neo4j.py`.

Two neighbours share the store on purpose: a second project with a different shape, and a branch
overlay of the first. A read that leaked across `project_id` would count them, and the exact
numbers below would move.
"""

from __future__ import annotations

from graph_service.domain import knowledge_gaps, stats
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)

_P = "proj-a"
_Q = "proj-b"
_OVERLAY = f"{_P}::overlay/branch/repo-1/feature"


async def _write_project(repo: Neo4jRepository, pid: str, *, extra_classes: int = 0) -> None:
    module = f"{pid}::python_module/app.core"
    service = f"{pid}::python_class/app.core.Service"
    helper = f"{pid}::python_class/app.core.Helper"
    run = f"{pid}::python_function/app.core.run"
    in_core = {"project_id": pid, "file_path": "app/core.py"}
    module_props = {"project_id": pid, "name": "core", "loc": 100, "path": "app/core.py"}
    await repo.upsert_node("PythonModule", module, module_props)
    await repo.upsert_node("Class", service, {**in_core, "name": "Service", "loc": 40})
    await repo.upsert_node("Class", helper, {**in_core, "name": "Helper", "loc": 10})
    await repo.upsert_node("Function", run, {**in_core, "name": "run", "loc": 5})
    for name, severity in (("god", "high"), ("minor", "low")):
        await repo.upsert_node("ArchSmell", f"{pid}::smell/{name}", {"project_id": pid, "severity": severity})
    for i in range(extra_classes):
        await repo.upsert_node("Class", f"{pid}::python_class/app.extra.C{i}", {"project_id": pid, "loc": 7})
    await repo.create_edge(module, service, "DEFINES")
    await repo.create_edge(helper, service, "DEPENDS_ON")
    await repo.create_edge(run, service, "CALLS")


async def test_stats_answer_exactly_for_one_project(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _write_project(graph_repo, _P)
    await _write_project(graph_repo, _Q, extra_classes=3)
    overlay_class = f"{_OVERLAY}::python_class/app.core.Service"
    await graph_repo.upsert_node("Class", overlay_class, {"project_id": _OVERLAY, "loc": 999})

    result = await stats.get_stats(graph_repo, _P)

    assert result["nodes_by_type"] == {"PythonModule": 1, "Class": 2, "Function": 1, "ArchSmell": 2}
    assert result["total_nodes"] == 6
    assert result["edges_by_type"] == {"DEFINES": 1, "DEPENDS_ON": 1, "CALLS": 1}
    assert result["total_edges"] == 3
    assert result["total_loc"] == 155, "100 + 40 + 10 + 5: the neighbour's and the overlay's loc must not leak in"
    assert result["major_smells"] == 1, "high counts, low does not"
    # Control: the neighbour is really there, with its own numbers, so the equalities above
    # measured a separation rather than an empty store.
    assert (await stats.get_stats(graph_repo, _Q))["total_nodes"] == 9


async def test_a_gap_is_reported_with_its_type_not_the_marker(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _write_project(graph_repo, _P)
    await _write_project(graph_repo, _Q)

    gaps = (await knowledge_gaps.find_knowledge_gaps(graph_repo, _P, min_importance=2))["gaps"]

    assert [(g["fqn"], g["node_type"], g["importance"]) for g in gaps] == [
        (f"{_P}::python_class/app.core.Service", "Class", 2),
    ], "Service is depended on twice inside its project, documented by nobody, and it is a Class"
