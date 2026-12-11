"""Dependency analysis domain logic — DSM and impact.

The DSM feeds the health score (``health_score.py``) and impact feeds
task-workspace-service's diff enrichment through ``GetImpact``; each impact row
carries its package's Martin metrics (``_parse_coupling_record``). The REST routes,
the Dependencies page and the ``analyze_dependencies`` MCP tool were removed
(ADR-114), and the project-wide coupling read went with them: nothing else asked
for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import CODE_PACKAGE_MARKER, project_scope_match

from graph_service.domain.fqn import (
    ensure_display_name,
    extract_display_name,
    resolve_fqn,
)
from graph_service.queries.helpers import (
    NT_DEP,
    float_or_none,
    int_or_zero,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

# The source starts from `Entity(project_id)` and keeps its label as a test: the label alone has no
# index on `project_id`, and this read took every package of every project — 744 075 store accesses
# and 2 s for ai_council on the stand (knowledge/note/83f3560a763344c9a3338c5735aff572).
DSM_CYPHER_PACKAGE = (
    f"{project_scope_match('a', CODE_PACKAGE_MARKER)}"
    "AND coalesce(a.is_test, 'false') <> 'true' "
    "MATCH (a)-[r:DEPENDS_ON]->(b) WHERE b:CodePackage "
    "AND coalesce(b.is_test, 'false') <> 'true' "
    "RETURN a.fqn AS source, b.fqn AS target, "
    "COALESCE(r.weight, 1) AS weight"
)

# Impact edge sets by granularity. DEPENDS_ON exists only at package /
# namespace level; python modules relate via IMPORTS; classes and functions
# relate via CALLS / INHERITS / USES_TYPE / IMPLEMENTS. The first set the
# target node actually participates in is used — so a class gets an honest
# class-level impact instead of silent zeros (M3).
_IMPACT_REL_SETS: tuple[str, ...] = (
    "DEPENDS_ON",
    "IMPORTS",
    "CALLS|INHERITS|USES_TYPE|IMPLEMENTS",
)

_DEP_FIELDS = (
    f"RETURN dep.fqn AS fqn, dep.name AS name, {NT_DEP} AS node_type, "
    "dep.afferent_coupling AS afferent_coupling, "
    "dep.efferent_coupling AS efferent_coupling, "
    "dep.instability AS instability, dep.abstractness AS abstractness, "
    "dep.distance_from_main AS distance_from_main"
)


_NOT_TEST_DEP = "WHERE coalesce(dep.is_test, 'false') <> 'true' "


# Every lookup below finds its target by fqn through `:Entity`, the label with an fqn index on
# every node. Unlabelled, the planner walked every node (or every relationship of the kind) and
# filtered — measured as AllNodesScan on production, 2026-09-15.
def _impact_forward_cypher(rels: str) -> str:
    return (
        f"MATCH (n:Entity {{fqn: $fqn, project_id: $pid}})-[:{rels}]->(dep) "
        + _NOT_TEST_DEP
        + _DEP_FIELDS
    )


def _impact_reverse_cypher(rels: str) -> str:
    return (
        f"MATCH (dep)-[:{rels}]->(n:Entity {{fqn: $fqn, project_id: $pid}}) "
        + _NOT_TEST_DEP
        + _DEP_FIELDS
    )


def _impact_transitive_cypher(rels: str) -> str:
    return (
        f"MATCH (dep)-[:{rels}*1..3]->(n:Entity {{fqn: $fqn, project_id: $pid}}) "
        + _NOT_TEST_DEP
        + "RETURN count(DISTINCT dep) AS cnt"
    )


def _participation_cypher(rels: str) -> str:
    return (
        f"MATCH (n:Entity {{fqn: $fqn, project_id: $pid}}) "
        f"RETURN EXISTS((n)-[:{rels}]-()) AS has_edges LIMIT 1"
    )


NAME_LOOKUP_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) "
    "RETURN n.name AS name LIMIT 1"
)

def _parse_coupling_record(vals: dict[str, Any]) -> dict[str, Any]:
    """Parse a coupling record from Cypher query result."""
    fqn = vals.get("fqn", "")
    return {
        "fqn": fqn,
        "name": ensure_display_name(vals.get("name"), fqn, vals.get("node_type", "")),
        "node_type": vals.get("node_type", ""),
        "afferent_coupling": int_or_zero(vals.get("afferent_coupling")),
        "efferent_coupling": int_or_zero(vals.get("efferent_coupling")),
        # None, not 0.0 — see `float_or_none`. Zero is a verdict here, and an unmeasured
        # package has not earned it.
        "instability": float_or_none(vals.get("instability")),
        "abstractness": float_or_none(vals.get("abstractness")),
        "distance_from_main": _distance_from_main(vals),
    }


def _distance_from_main(vals: dict[str, Any]) -> float | None:
    """Martin's distance from the main sequence: D = |A + I - 1|, or ``None`` if either half is
    missing.

    No analysis layer persists ``distance_from_main`` (abstractness comes
    from L3, instability from L2 — different layers, no ordered writer), so
    it is computed here at read time from the two stored inputs. A stored
    value, if one ever appears, takes precedence.

    ## Both inputs can be absent, and defaulting them produces the WORST verdict

    The docstring above named the layer split and stopped there. Underneath it sat a second
    trap: each stored value can itself be missing, and reading both as zero gives
    ``|0 + 0 - 1| = 1.0`` — the maximum possible distance, the worst architectural verdict this
    metric can hand out. Measured on this install, **1 370 packages** landed there with no
    edges AND no classes: two absences of data rendered as a red row on the Coupling page
    (removed since, ADR-114 — the impact rows still carry the value), indistinguishable from
    a genuinely pathological package.

    So a package missing either half gets no distance at all. The reader is told nothing rather
    than told the worst.
    """
    stored = vals.get("distance_from_main")
    if stored is not None:
        return float_or_none(stored)
    abstractness = float_or_none(vals.get("abstractness"))
    instability = float_or_none(vals.get("instability"))
    if abstractness is None or instability is None:
        return None
    return round(abs(abstractness + instability - 1.0), 3)


def _cyclic_groups(adj: dict[str, list[str]]) -> list[list[str]]:
    """The packages that sit on a dependency cycle, as strongly connected groups of two or more.

    A group is a set of packages each reachable from every other — so every member is on some
    cycle, whichever way a walk would have met it. It replaced a depth-first search that recorded
    one cycle per back edge: that count followed the order the walk visited packages, and a package
    reached through a cross edge was on no recorded cycle at all. Iterative (Tarjan), because a
    project's DSM holds thousands of packages and recursion would run out of stack.
    """
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    groups: list[list[str]] = []
    counter = 0
    for start in sorted(adj):
        if start in index_of:
            continue
        work: list[tuple[str, int]] = [(start, 0)]
        while work:
            node, next_edge = work.pop()
            if next_edge == 0:
                index_of[node] = lowlink[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            neighbours = adj.get(node, [])
            descended = False
            for position in range(next_edge, len(neighbours)):
                neighbour = neighbours[position]
                if neighbour not in index_of:
                    work.append((node, position + 1))
                    work.append((neighbour, 0))
                    descended = True
                    break
                if neighbour in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[neighbour])
            if descended:
                continue
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index_of[node]:
                group: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    group.append(member)
                    if member == node:
                        break
                if len(group) > 1:
                    groups.append(sorted(group))
    return sorted(groups)


async def get_dsm(repo: Neo4jRepository, project_id: str) -> dict[str, Any]:
    """The package Design Structure Matrix with its cycles — DEPENDS_ON joins packages only."""
    rows = await repo.query(DSM_CYPHER_PACKAGE, pid=project_id)

    label_set: set[str] = set()
    cells: list[dict[str, Any]] = []
    adj: dict[str, list[str]] = {}

    for row in rows:
        source = str(row.get("source", ""))
        target = str(row.get("target", ""))
        weight = int_or_zero(row.get("weight", 1))

        if source and target and source != target:
            label_set.add(source)
            label_set.add(target)
            cells.append({"source": source, "target": target, "weight": weight})
            adj.setdefault(source, []).append(target)

    labels = sorted(label_set)
    names = [extract_display_name(lbl) for lbl in labels]

    return {"labels": labels, "names": names, "cells": cells, "cyclic_groups": _cyclic_groups(adj)}


async def get_impact(
    repo: Neo4jRepository, project_id: str, fqn: str,
) -> dict[str, Any]:
    """Get impact analysis for a specific entity at its own granularity.

    The edge set is chosen by what the target participates in:
    DEPENDS_ON (packages/namespaces) → IMPORTS (modules) →
    CALLS/INHERITS/USES_TYPE/IMPLEMENTS (classes/functions). A node with
    no dependency-like edges at all gets an explicit note — silent zeros
    are forbidden (M3).
    """
    full_fqn = await resolve_fqn(fqn, project_id, repo)

    name_rows = await repo.query(
        NAME_LOOKUP_CYPHER, fqn=full_fqn, pid=project_id,
    )
    target_name = extract_display_name(fqn)
    if name_rows:
        target_name = ensure_display_name(name_rows[0].get("name"), fqn)

    edge_kinds = ""
    for rels in _IMPACT_REL_SETS:
        rows = await repo.query(
            _participation_cypher(rels), fqn=full_fqn, pid=project_id,
        )
        if rows and rows[0].get("has_edges"):
            edge_kinds = rels
            break

    note = ""
    dependencies: list[dict[str, Any]] = []
    dependents: list[dict[str, Any]] = []
    transitive_count = 0

    if edge_kinds:
        fwd_rows = await repo.query(
            _impact_forward_cypher(edge_kinds), fqn=full_fqn, pid=project_id,
        )
        rev_rows = await repo.query(
            _impact_reverse_cypher(edge_kinds), fqn=full_fqn, pid=project_id,
        )
        trans_rows = await repo.query(
            _impact_transitive_cypher(edge_kinds), fqn=full_fqn, pid=project_id,
        )
        dependencies = [_parse_coupling_record(r) for r in fwd_rows]
        dependents = [_parse_coupling_record(r) for r in rev_rows]
        transitive_count = int_or_zero(
            trans_rows[0].get("cnt") if trans_rows else None,
        )
    else:
        note = (
            f"'{fqn}' participates in no dependency-like edges "
            "(DEPENDS_ON / IMPORTS / CALLS / INHERITS / USES_TYPE / "
            "IMPLEMENTS) — impact is empty by construction, not because "
            "the entity was analyzed as unused."
        )

    result = {
        "target_fqn": fqn,
        "target_name": target_name,
        "dependents": dependents,
        "dependencies": dependencies,
        "transitive_dependents_count": transitive_count,
    }
    if edge_kinds:
        result["edge_kinds"] = edge_kinds
    if note:
        result["note"] = note
    return result
