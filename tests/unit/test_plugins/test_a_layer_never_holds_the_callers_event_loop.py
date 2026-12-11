"""A layer computing never holds the event loop of the process that asked for it.

The defect, measured 2026-10-23 on the dev stand: analysis-worker ran each layer in
``asyncio.to_thread``, in the interpreter its event loop shares with every RPC, heartbeat and HTTP
request of the process. Whatever a layer did without letting go of that interpreter stopped all of
them — up to 153 s, 38 times in a day, during L3 of a Python project — and a graph-service answer that
had already arrived was read after its deadline (``purge_orphans: Deadline exceeded``).

The input here is the plainest such case there is: ``ast.parse`` of one large file, a single C call
that keeps the interpreter for as long as it parses (L2 for Python parses every file with it). The
control runs the SAME pipeline on the SAME input in this process and must see the stall — without
it, a green result could mean the input was too small to stall anything.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisResult
from ai_council_plugins.layer_process import LayerCallbacks, PipelineRequest
from ai_council_plugins.runner import _run_pipeline, run_analysis, run_analysis_async, run_analysis_collected

from tests.loop_pause import worst_pause_while

_REFERENCE = Path(__file__).resolve().parents[2] / "reference" / "projects"

#: How long the loop may go without a turn while a layer computes elsewhere. Generous on purpose: the
#: run under test still spawns a process and decodes each layer in this one.
_LOOP_MAY_PAUSE_S = 0.5

#: What the control must stall for, at least, for the input to count as one that CAN stall the loop.
_CONTROL_STALLS_AT_LEAST_S = 1.0


def _project_with_one_large_file(root: Path) -> Path:
    package = root / "app"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "small.py").write_text("from app import generated\n\ndef use():\n    return generated.f1(1, 2)\n")
    (package / "generated.py").write_text(
        "".join(f"def f{i}(a, b):\n    return a + b * {i}\n\n" for i in range(110_000)),
    )
    return root


@pytest.mark.usefixtures("frozen_history")
@pytest.mark.asyncio
async def test_a_layer_holding_the_interpreter_does_not_stall_the_caller(tmp_path: Path) -> None:
    project = _project_with_one_large_file(tmp_path)
    layers: dict[str, AnalysisResult] = {}

    async def keep(key: str, _display: str, result: AnalysisResult) -> None:
        layers[key] = result

    in_process = await worst_pause_while(lambda: _run_pipeline(
        PipelineRequest(project, "p1", ["python"], ["L1_structure", "L2_dependencies"]), LayerCallbacks(),
    ))
    elsewhere = await worst_pause_while(lambda: run_analysis_async(
        project, "p1", ["python"], ["L1_structure", "L2_dependencies"], on_layer_complete=keep,
    ))

    assert in_process >= _CONTROL_STALLS_AT_LEAST_S, (
        f"the control paused the loop only {in_process:.2f}s — the input cannot tell a stall from none"
    )
    assert elsewhere < _LOOP_MAY_PAUSE_S, (
        f"the loop went {elsewhere:.2f}s without a turn while a layer computed in the layer process"
    )
    assert "L2_dependencies" in layers, "the run must have computed what the control computed"


def _rows(result: AnalysisResult) -> tuple[list[str], list[str]]:
    return sorted(map(repr, result.nodes)), sorted(map(repr, result.edges))


def _other_attributes(result: AnalysisResult) -> dict[str, object]:
    return {name: value for name, value in vars(result).items() if name not in ("nodes", "edges")}


@pytest.mark.asyncio
@pytest.mark.parametrize("project", ["python_clean_arch", "java_spring"])
async def test_the_layer_process_hands_over_exactly_what_the_pipeline_computes(project: str) -> None:
    """Every layer, every row, every attribute: the child's results equal an in-process run's.

    Row ORDER is not compared, because it is not the pipeline's to keep: L1 and L2 emit some rows by
    iterating sets of strings, whose order differs between any two interpreters. Measured 2026-10-23
    on ``java_spring``: two in-process runs under ``PYTHONHASHSEED=1`` and ``=2`` differ in the order
    of L1 and L2 rows and in nothing else. The store MERGEs by fqn, so the order carries nothing.
    """
    path = _REFERENCE / project

    handed_over = await run_analysis_collected(path, "p1")
    computed_here = await asyncio.to_thread(run_analysis, path, "p1")

    assert handed_over.keys() == computed_here.keys()
    for key, result in computed_here.items():
        assert _rows(handed_over[key]) == _rows(result), f"{key}: rows changed crossing the boundary"
        assert _other_attributes(handed_over[key]) == _other_attributes(result), (
            f"{key}: an attribute changed or went missing crossing the boundary"
        )
        assert type(handed_over[key]) is type(result)
