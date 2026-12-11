"""Pipelines a test hands to the layer process in place of the real one.

Each is what ``run_in_layer_process(..., pipeline="tests.layer_process_doubles:<name>")`` runs in the
CHILD instead of ``ai_council_plugins.runner._run_pipeline``: it takes ``(request, callbacks)`` and
drives the callbacks the way the real pipeline does. So the boundary under test is the real one — a
real child process, real pipes, real frames — and only what computes the layers is a stand-in.

The child imports this module by name, so the repository root must be on the child's
``PYTHONPATH``; the tests that use it set it (``child_sees_the_tests`` in their module).
"""

from __future__ import annotations

import asyncio
import os
import signal
import time
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData

if TYPE_CHECKING:
    from ai_council_plugins.layer_process import LayerCallbacks, PipelineRequest


class Boom(BaseException):
    """A C-extension style failure: not an ``Exception``, and not picklable on purpose."""

    def __reduce__(self) -> str:  # pragma: no cover — the point is that nothing may call it
        raise TypeError("Boom does not cross a process boundary")


def layer(key: str, *, nodes: int = 0, edges: int = 0, **metadata: object) -> AnalysisResult:
    """A layer result with *nodes* and *edges* rows, carrying *metadata*."""
    return AnalysisResult(
        layer=key,
        language=Language.PYTHON,
        nodes=[NodeData(fqn=f"{key}/n{i}", label="Class", properties={"i": i}) for i in range(nodes)],
        edges=[EdgeData(f"{key}/n{i}", f"{key}/n{i + 1}", "CALLS") for i in range(edges)],
        metadata=dict(metadata),
    )


async def echo_the_replacement(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """L1 goes out; what the parent hands back is what L2 is built from, as the real runner does."""
    assert callbacks.on_layer_complete is not None
    replacement = await callbacks.on_layer_complete("L1_structure", "L1", layer("L1_structure", nodes=3))
    seen = None if replacement is None else (replacement.metadata.get("marker"), len(replacement.nodes))
    await callbacks.on_layer_complete("L2_dependencies", "L2", layer("L2_dependencies", saw=seen))


async def crash_one_layer(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """A layer crashes with an exception that cannot be pickled; the run goes on to the next."""
    assert callbacks.on_layer_error is not None and callbacks.on_layer_complete is not None
    await callbacks.on_layer_error("L7_ddd", "L7", Boom("weight vector not the same size"))
    await callbacks.on_layer_complete("L8_smells", "L8", layer("L8_smells", nodes=1))


async def die_inside_a_layer(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """The process is killed while a layer computes — the kernel's OOM killer does exactly this."""
    assert callbacks.on_layer_start is not None
    await callbacks.on_layer_start("L3", 3, 12)
    os.kill(os.getpid(), signal.SIGKILL)


async def fail_outside_a_layer(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """The pipeline itself raises — before any layer, as an unknown layer name does."""
    raise ValueError("unknown layer 'L99'")


async def write_to_stdout(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """A plugin that prints, and a C library that writes to fd 1, before a layer is handed over."""
    assert callbacks.on_layer_complete is not None
    print("a plugin printing to stdout", flush=True)
    os.write(1, b"a C library writing to fd 1\n")
    await callbacks.on_layer_complete("L1_structure", "L1", layer("L1_structure", nodes=5, edges=4))


async def hold_a_layer(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """A layer that never finishes, holding its process the way a long C call does."""
    assert callbacks.on_layer_start is not None
    await callbacks.on_layer_start("L3", 3, 12)
    while True:
        time.sleep(1)


async def echo_the_preloaded(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """Report what arrived as preloaded results, so the parent can compare it with what it sent."""
    assert callbacks.on_layer_complete is not None
    preloaded = request.preloaded_results
    arrived = None if preloaded is None else {
        key: (len(r.nodes), len(r.edges), r.metadata, r.errors) for key, r in preloaded.items()
    }
    await callbacks.on_layer_complete("L9_quality", "L9", layer("L9_quality", arrived=arrived))


async def stream_synthetic_layers(request: PipelineRequest, callbacks: LayerCallbacks) -> None:
    """``layers`` layers of ``nodes``/``edges`` rows each, built one at a time and dropped once sent.

    The sizes travel in ``request.layers`` as ``["<count>", "<nodes>", "<edges>"]`` — a field the
    real pipeline reads as layer names, borrowed here because the double takes no other input.
    """
    assert callbacks.on_layer_complete is not None and request.layers is not None
    count, nodes, edges = (int(v) for v in request.layers)
    for index in range(count):
        key = f"S{index}"
        result = AnalysisResult(
            layer=key,
            language=Language.JAVA,
            # Shaped like keycloak's L3 rows, which the scale profile's decode cost was measured on.
            nodes=[
                NodeData(
                    fqn=f"java_method/keycloak.org.keycloak.services.R{index}.m{i}",
                    label="Function",
                    properties={"name": f"m{i}", "loc": i % 900, "file_path": f"services/R{index}/F{i % 997}.java"},
                )
                for i in range(nodes)
            ],
            edges=[
                EdgeData(f"java_method/keycloak.A{index}.{i}", f"java_method/keycloak.B{index}.{i}", "CALLS")
                for i in range(edges)
            ],
        )
        await callbacks.on_layer_complete(key, key, result)
        del result
        await asyncio.sleep(0)
