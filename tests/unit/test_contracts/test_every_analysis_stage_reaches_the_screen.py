"""Every value an analysis run writes as its ``current_layer`` has a place on the analysis page.

The page lights the stage whose ``key`` equals the job's ``current_layer``
(``ui/src/features/analysis/lib/analysis-stages.ts``). A value with no stage lights nothing. On
2026-09-30 that was the state of the longest stretch of a large run: ``vectorizing`` — 38 of 49
minutes on keycloak — had no stage, and neither had ``parsing``, ``analyzing``, ``GitCoupling`` or
the queue's ``starting``; ``L5`` stood before ``L6`` although the runner runs L6 first, so L5 read
as done before it had started. A hand-kept list on the page had drifted from every producer.

The producers are read here, never listed:

* the analysis runner — ``PIPELINE_STEPS`` display names, imported; the worker writes the name
  ``on_layer_start`` receives (``_update_layer_progress``, checked below);
* every call in ``orchestrator_service/workflows`` of the three helpers that write a job's
  status — ``_update_progress``, ``_report_external_progress``, ``_mark_job`` — walked by AST.
  A workflow that writes a job's status any other way fails this gate by name, so a fourth road
  cannot appear without this file learning to read it.

**What this gate does not do:** check a stage's words, or how the page draws a state — the vitest
suites beside the table do. A layer written through a variable it cannot resolve fails the gate
rather than being guessed.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_TABLE = _ROOT / "ui" / "src" / "features" / "analysis" / "lib" / "analysis-stages.ts"
_WORKFLOWS = _ROOT / "services" / "orchestrator" / "src" / "orchestrator_service" / "workflows"
_WORKER_CORE = _ROOT / "services" / "analysis-worker" / "src" / "analysis_worker" / "core.py"

#: The helpers that write a job's status, and where each takes the layer: (parameter, position
#: among the arguments after ``self``). The status is always the second argument, except for
#: ``_report_external_progress``, which only ever reports a RUNNING phase.
_HELPERS: dict[str, tuple[str, int]] = {
    "_update_progress": ("current_layer", 2),
    "_report_external_progress": ("phase", 1),
    "_mark_job": ("layer", 2),
}
_ALWAYS_RUNNING = {"_report_external_progress"}


@dataclass(frozen=True)
class _Write:
    status: str
    layer: str
    where: str


# -- the page's table ----------------------------------------------------------------------------


def _block(body: str, name: str) -> str:
    match = re.search(rf"^export const {name}\b[^=]*= [\[{{]\n(.*?)^[\]}}]\n", body, re.DOTALL | re.M)
    assert match is not None, f"{name} is not declared in {_TABLE.relative_to(_ROOT)}"
    return match.group(1)


def _page_stages() -> list[str]:
    keys = re.findall(r"^\s+key: '([\w-]+)',$", _block(_TABLE.read_text(encoding="utf-8"), "ANALYSIS_PHASES"), re.M)
    # Twenty today. The floor proves the line shape matched: an empty list would satisfy every
    # assertion below without reading anything.
    assert len(keys) >= 15, f"read {keys} from the stage table — did its line shape move?"
    return keys


def _page_markers() -> set[str]:
    names = set(re.findall(r"^  (\w+): \{$", _block(_TABLE.read_text(encoding="utf-8"), "NO_STAGE_MARKERS"), re.M))
    assert names, "read no marker from NO_STAGE_MARKERS — did its line shape move?"
    return names


# -- the producers -------------------------------------------------------------------------------


def _runner_layers() -> list[str]:
    from ai_council_plugins.runner import PIPELINE_STEPS

    names = [display for _key, display, _hook in PIPELINE_STEPS]
    assert len(names) >= 10, names
    return names


def _string(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _argument(call: ast.Call, name: str, position: int) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return call.args[position] if len(call.args) > position else None


def _workflow_writes() -> list[_Write]:
    writes: list[_Write] = []
    for path in sorted(_WORKFLOWS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # A helper forwards its own parameter; its body is the road, not a value on it.
        helpers = {
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef) and node.name in _HELPERS
        }
        inside_helpers = {id(child) for helper in helpers for child in ast.walk(helper)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            helper = node.func.attr
            if helper not in _HELPERS or id(node) in inside_helpers:
                continue
            where = f"{path.name}:{node.lineno}"
            parameter, position = _HELPERS[helper]
            layer_node = _argument(node, parameter, position)
            layer = "" if layer_node is None else _string(layer_node)
            assert layer is not None, (
                f"{where}: {helper} is given a layer this gate cannot read "
                f"({ast.unparse(layer_node) if layer_node else '?'}) — write it as a literal"
            )
            status = "running" if helper in _ALWAYS_RUNNING else _string(_argument(node, "status", 1))
            assert status is not None, f"{where}: {helper} is given a status this gate cannot read"
            writes.append(_Write(status=status, layer=layer, where=where))
    return writes


def test_no_workflow_writes_a_job_status_by_a_road_this_gate_cannot_read() -> None:
    """Every `update_job_progress` dispatch in the workflows sits inside one of the helpers."""
    for path in sorted(_WORKFLOWS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            dispatches = [
                node for node in ast.walk(function)
                if isinstance(node, ast.Call) and node.args
                and isinstance(node.args[0], ast.Name) and node.args[0].id == "update_job_progress"
            ]
            if dispatches and function.name not in _HELPERS:
                raise AssertionError(
                    f"{path.name}:{dispatches[0].lineno}: {function.name} dispatches "
                    "update_job_progress directly. Route it through a helper this gate reads, or "
                    "teach _HELPERS where that function takes the layer.",
                )


def test_every_helper_still_takes_the_layer_where_this_gate_reads_it() -> None:
    seen: set[str] = set()
    for path in sorted(_WORKFLOWS.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef) and node.name in _HELPERS:
                parameter, position = _HELPERS[node.name]
                parameters = [a.arg for a in node.args.args[1:]] + [a.arg for a in node.args.kwonlyargs]
                assert parameter in parameters, f"{path.name}: {node.name} no longer takes {parameter!r}"
                if parameter in [a.arg for a in node.args.args[1:]]:
                    assert parameters.index(parameter) == position, (
                        f"{path.name}: {node.name} takes {parameter!r} at a new position"
                    )
                seen.add(node.name)
    assert seen == set(_HELPERS), f"helpers not found in the workflows: {set(_HELPERS) - seen}"


def test_the_worker_writes_the_name_the_runner_announces() -> None:
    """The runner's display name is what lands in the row — not a key, not a reworded label."""
    tree = ast.parse(_WORKER_CORE.read_text(encoding="utf-8"))
    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_update_layer_progress"
    )
    first = function.args.args[1].arg
    written = [
        keyword.value for node in ast.walk(function) if isinstance(node, ast.Call)
        for keyword in node.keywords if keyword.arg == "current_layer"
    ]
    assert len(written) == 1 and isinstance(written[0], ast.Name) and written[0].id == first, (
        "_update_layer_progress no longer writes its layer name unchanged"
    )


# -- the contract --------------------------------------------------------------------------------


def _reported_while_running() -> set[str]:
    running = {w.layer for w in _workflow_writes() if w.status == "running" and w.layer}
    return running | set(_runner_layers())


def test_the_gate_reads_the_values_it_was_written_for() -> None:
    """Positive control: the values whose absence from the page this gate was written for."""
    reported = _reported_while_running()
    for value in ("vectorizing", "parsing", "analyzing", "GitCoupling", "starting", "linking"):
        assert value in reported, f"{value!r} is no longer reported — the walk may have gone blind"


def test_every_value_a_running_job_carries_has_a_place() -> None:
    missing = _reported_while_running() - set(_page_stages()) - _page_markers()
    assert not missing, (
        f"these current_layer values light nothing on the analysis page: {sorted(missing)} — "
        "add a stage (or a marker) to ANALYSIS_PHASES in analysis-stages.ts"
    )


def test_every_value_a_finished_job_names_has_a_place() -> None:
    finished = {w.layer: w.where for w in _workflow_writes() if w.status != "running" and w.layer}
    missing = {layer: where for layer, where in finished.items()
               if layer not in _page_markers() and layer not in _page_stages()}
    assert not missing, f"a finished job names a layer the page cannot say: {missing}"


def test_no_stage_waits_for_a_value_nobody_writes() -> None:
    dead = set(_page_stages()) - _reported_while_running()
    assert not dead, f"stages no producer reports, which can never light: {sorted(dead)}"


def test_no_marker_waits_for_a_value_nobody_writes() -> None:
    written = {w.layer for w in _workflow_writes() if w.layer}
    dead = _page_markers() - written
    assert not dead, f"markers no producer writes: {sorted(dead)}"


def test_the_page_lists_the_layers_in_the_order_the_runner_runs_them() -> None:
    runner = _runner_layers()
    page = [key for key in _page_stages() if key in set(runner)]
    assert page == runner, f"runner order {runner}, page order {page}"
