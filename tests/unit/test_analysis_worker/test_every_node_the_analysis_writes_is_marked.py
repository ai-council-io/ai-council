"""Every node the analysis writes carries the mark a project clear deletes by (ADR-180).

"Clear analysis data" deletes a node only when it says the analysis wrote it; an unmarked node
is kept. So a node this service writes WITHOUT the mark is left behind by every clear — stale
data, the recoverable direction — and nothing else reports it. The mark is therefore stamped
where every analysis node is born: `node_row`, the one function that builds a `NodeRow`
(`ai_council_shared.graph_batch`) in analysis-worker. Storage, re-analysis, task overlays and
external findings all send through it; a new writer that builds its own row would bypass the
mark, which is what the last test refuses.
"""

from __future__ import annotations

import ast
from pathlib import Path

import analysis_worker
from ai_council_plugins.context import NodeData
from ai_council_shared.graph_origin import ANALYSIS_ORIGIN, ORIGIN_PROPERTY
from analysis_worker.storage import node_row

PID = "11111111-1111-1111-1111-111111111111"
_SRC = Path(analysis_worker.__file__).resolve().parent


def test_a_node_the_analysis_writes_is_marked_as_its_own() -> None:
    row = node_row(NodeData(fqn=f"{PID}::python_class/a.B", label="Class"), PID)
    assert row.properties[ORIGIN_PROPERTY] == ANALYSIS_ORIGIN


def test_a_plugin_cannot_write_a_different_origin() -> None:
    # A plugin property of the same name must not decide what a clear may delete: the writer
    # owns the mark the way it owns `project_id`.
    node = NodeData(
        fqn=f"{PID}::python_class/a.B", label="Class",
        properties={ORIGIN_PROPERTY: "someone-else"},
    )
    assert node_row(node, PID).properties[ORIGIN_PROPERTY] == ANALYSIS_ORIGIN


def test_a_plugin_s_none_does_not_unset_the_mark() -> None:
    # `None` becomes an absent property, and the store REMOVES absent properties — a plugin's
    # `None` under the mark would strip it off a node that an earlier run marked.
    node = NodeData(
        fqn=f"{PID}::python_class/a.B", label="Class", properties={ORIGIN_PROPERTY: None},
    )
    row = node_row(node, PID)
    assert ORIGIN_PROPERTY not in row.absent_properties
    assert row.properties[ORIGIN_PROPERTY] == ANALYSIS_ORIGIN


def _node_row_builders() -> dict[str, list[str]]:
    """Every function in analysis-worker's source that constructs a node for the graph.

    Both shapes are held: the `NodeRow` a bulk write carries, and the `UpsertNodeRequest` of the
    single-node RPC, which would bypass the mark just as well.
    """
    found: dict[str, list[str]] = {}
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(func):
                if not isinstance(call, ast.Call):
                    continue
                name = (
                    call.func.id if isinstance(call.func, ast.Name)
                    else call.func.attr if isinstance(call.func, ast.Attribute) else ""
                )
                if name in {"NodeRow", "UpsertNodeRequest"}:
                    where = f"{path.relative_to(_SRC)}:{call.lineno}"
                    found.setdefault(func.name, []).append(where)
    return found


def test_every_node_request_is_built_where_the_mark_is_stamped() -> None:
    builders = _node_row_builders()
    # Control: the walk must see the one site it is about, or an empty answer would pass.
    assert "node_row" in builders, f"the walk found no builder at all: {builders}"
    others = {name: sites for name, sites in builders.items() if name != "node_row"}
    assert not others, (
        "an analysis-worker function builds its own graph node, so its nodes skip the "
        "analysis mark and every clear leaves them behind (ADR-180) — build it with "
        f"`node_row`: {others}"
    )
