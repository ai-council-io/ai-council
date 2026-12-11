"""Ten times the largest analysis run crosses the layer-process boundary without stalling the caller.

What grows here is every layer's rows, and all of them cross once, from the layer process to the
worker (ADR-216). The largest run measured is keycloak's — 227 203 nodes and 536 530 edges, its
largest layer L3 at 100 568 / 359 510 (``tests/scale_profile.py``, ``KEYCLOAK_PIPELINE``). This test
sends ten such runs' rows through a REAL child and the real parent side, in layers no larger than
keycloak's largest, and holds three things that fail at volume and not on a small fixture:

- no frame carries more than 2 000 rows, so no decode in the caller holds its interpreter for long —
  measured 2026-10-23, 2 000 such rows decode in about a millisecond and a whole L3 in 0.6 s;
- the caller's event loop never goes half a second without a turn while ten runs arrive;
- the caller holds no layer it has handed on: by the time a layer arrives, every layer before the
  previous one is gone — a boundary that kept what it handed over would hold ten runs by the end.

What it does NOT run: one layer ten times keycloak's L3 (a million nodes, 3.6 million edges). It
would cost each process well over a gigabyte to materialise, and what keeps it safe — rows per frame
— does not depend on the layer's size; that bound is what the first assertion pins.
"""

from __future__ import annotations

import math
import os
import weakref
from pathlib import Path

import pytest
from ai_council_plugins import layer_process
from ai_council_plugins.context import AnalysisResult
from ai_council_plugins.layer_process import LayerCallbacks, PipelineRequest, run_in_layer_process

from tests.loop_pause import worst_pause_while
from tests.scale_profile import HEADROOM, KEYCLOAK_PIPELINE

_ROOT = Path(__file__).resolve().parents[3]

#: Rows the measured decode cost was taken at. Raising it is a decision: re-measure, then move this.
_ROWS_PER_FRAME_MEASURED = 2_000
_LOOP_MAY_PAUSE_S = 0.5


@pytest.fixture(autouse=True)
def child_sees_the_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(_ROOT), os.environ.get("PYTHONPATH")])))


@pytest.mark.asyncio
# The pause is measured over what this test builds: unfrozen, a full collection in a process that
# collected `tests/unit` walks 1.5 million objects the boundary never made (0.76 s against 0.5,
# reproduced 2026-10-25; the release gate read 1.47 s).
@pytest.mark.usefixtures("frozen_history")
async def test_ten_runs_rows_arrive_in_small_frames_without_stalling_or_piling_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scale = KEYCLOAK_PIPELINE
    total_nodes, total_edges = scale.run_nodes * HEADROOM, scale.run_edges * HEADROOM
    layers = math.ceil(max(total_nodes / scale.layer_nodes, total_edges / scale.layer_edges))
    per_layer_nodes, per_layer_edges = math.ceil(total_nodes / layers), math.ceil(total_edges / layers)

    frame_rows: list[int] = []
    real_add = layer_process._Assembly.add  # noqa: SLF001 — the frame the caller decodes is the subject

    def counting_add(self: layer_process._Assembly, rows: list[object]) -> None:  # noqa: SLF001
        frame_rows.append(len(rows))
        real_add(self, rows)

    monkeypatch.setattr(layer_process._Assembly, "add", counting_add)  # noqa: SLF001

    arrived = {"nodes": 0, "edges": 0}
    handed_on: list[weakref.ref[AnalysisResult]] = []
    still_held: list[int] = []

    async def take(_key: str, _display: str, result: AnalysisResult) -> None:
        arrived["nodes"] += len(result.nodes)
        arrived["edges"] += len(result.edges)
        # Layers before the previous one: nothing on the caller's side may still hold them.
        still_held.append(sum(ref() is not None for ref in handed_on[:-1]))
        handed_on.append(weakref.ref(result))

    worst_pause = await worst_pause_while(lambda: run_in_layer_process(
        PipelineRequest(
            Path("/nonexistent"), "p1", layers=[str(layers), str(per_layer_nodes), str(per_layer_edges)],
        ),
        LayerCallbacks(on_layer_complete=take),
        pipeline="tests.layer_process_doubles:stream_synthetic_layers",
    ))

    assert arrived == {"nodes": layers * per_layer_nodes, "edges": layers * per_layer_edges}
    assert arrived["nodes"] >= total_nodes and arrived["edges"] >= total_edges
    assert max(frame_rows) <= _ROWS_PER_FRAME_MEASURED, (
        f"a frame carried {max(frame_rows)} rows; the caller decodes a frame in one go"
    )
    assert len(still_held) == layers
    assert max(still_held) == 0, (
        f"{max(still_held)} layers handed on were still alive when a later one arrived — "
        "the boundary keeps what it hands over"
    )
    assert worst_pause < _LOOP_MAY_PAUSE_S, (
        f"the caller's loop went {worst_pause:.2f}s without a turn while {layers} layers arrived"
    )
