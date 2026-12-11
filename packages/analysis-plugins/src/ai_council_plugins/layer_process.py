"""The analysis pipeline computes in a process of its own; its caller's event loop only moves results.

What this does NOT do, first:

- It does not make a layer faster, and it does not bound how long one runs. A layer that never ends
  keeps its process busy until the caller's own deadline (a Temporal activity's ``start_to_close``)
  cancels the run — and then the process is stopped with it. Nor does it end the run inside the
  activity's allowance (``ai_council_shared.work_allowance``, ADR-115): analysis-worker opens none, so
  such a run is named by Temporal's cancellation, not by this module. The child writes nothing
  durable, so a cancelled one leaves nothing behind.
- It does not outlive its process. When the layer process dies — a crash in native code, the kernel's
  OOM killer, any signal — the run ends with :class:`LayerProcessError` naming the layer it was
  computing, and the layers after it are not computed: what they read died with the process. A retry
  of the activity resumes from the layers already stored (``LayerMetadata.job_id``, ADR-060).
- It does not carry back what a callback changes IN PLACE. A layer's result reaches the caller as a
  copy; only a REPLACEMENT that ``on_layer_complete`` returns travels back to the layers after it.
  (Checked 2026-10-23: the one in-place change the worker makes, ``stamp_analysed_heads`` on L9, is
  read by its store alone, and the store builds rows without touching the result.)
- It does not cover the edit hook's per-file road (``analysis_worker.reanalyze``), which calls plugin
  hooks in the worker's own interpreter, one file per call.
- It does not cap how many layer processes compute at once: each run has its own, and they share the
  worker container's CPU limit (``AI_COUNCIL_ANALYSIS_WORKER_CPUS``, none by default). Before this
  module one interpreter capped a worker at about one core for every analysis it ran; now concurrent
  analyses use a core each.
- A frame is bounded in ROWS (:data:`CHUNK_ROWS`), not in bytes: a row with huge properties makes its
  frame huge. A result's other attributes (``metadata``, ``errors``) cross in one frame.

Why it exists. A layer ran in ``asyncio.to_thread`` inside the worker, in the interpreter its event
loop shares with every RPC, heartbeat and HTTP request of the process. Whatever the layer did without
letting go of that interpreter — one C call such as ``ast.parse`` of a large file, a garbage collection
over the run's heap — stopped all of them. Measured 2026-10-23: ``ast.parse`` of a 6.7 MB file held the
loop for its whole 3.1 s; on the dev stand the worker's loop froze for up to 153 s, 38 times in a day,
while L3 of a Python project ran, and a graph-service answer that had already arrived was read after
its deadline (``purge_orphans: Deadline exceeded``). A process of its own has an interpreter of its own.

How. :func:`run_in_layer_process` spawns ``python -c <boot>`` and serves it over its stdin and stdout.
The child runs the very pipeline an in-process call runs (``ai_council_plugins.runner._run_pipeline``)
with callbacks that are messages, and each waits for the parent's answer — so the order is the
in-process order: a layer starts once the one before it is stored. A frame is a length and a pickle. A
result crosses as a head (its type and every attribute but ``nodes`` and ``edges``) and then its rows
in chunks of :data:`CHUNK_ROWS`; the parent decodes one chunk per turn of its loop, so no decode holds
its interpreter for long. The child takes fds 0 and 1 for the channel and points its own stdout at
stderr, so a stray ``print`` cannot land inside a frame; what it logs goes to the worker's stderr.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import faulthandler
import importlib
import itertools
import logging
import os
import pickle
import signal
import struct
import sys
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any, BinaryIO, TypeVar

from ai_council_shared.subprocess_reap import reaped

from ai_council_plugins.context import AffectedScope, AnalysisResult, Language

logger = logging.getLogger(__name__)

# Callback type: (layer_display_name, layer_index, total_layers) -> Awaitable
ProgressCallback = Callable[[str, int, int], Awaitable[None]]
# Callback type: (layer_key, layer_display_name, result) -> Awaitable.
# May return a replacement AnalysisResult that supersedes the just-run result in
# ``state.results`` for downstream layers — used on incremental runs to hand
# aggregate layers (L9/L10) the FULL persisted set instead of this run's delta
# (the in-memory result of an incremental layer is only the affected slice).
LayerCompleteCallback = Callable[
    [str, str, "AnalysisResult"], Awaitable["AnalysisResult | None"]
]
# Callback type: (layer_key, layer_display_name, exception) -> Awaitable.
# Invoked when a layer's analyzer CRASHES. The pipeline then continues with the
# remaining layers and the crashed one stays un-stored, so the run finishes
# ``completed_with_errors`` naming the layer instead of dying whole — see
# ``runner._report_layer_failure``.
LayerErrorCallback = Callable[[str, str, BaseException], Awaitable[None]]

#: Rows per frame. Measured 2026-10-23 on rows shaped like keycloak's L3 (100 568 nodes, 359 510
#: edges): a chunk of 2 000 decodes in about 1 ms, the whole layer in one call held the interpreter
#: for 0.6 s.
CHUNK_ROWS = 2_000

#: What the child runs unless a caller names another: the pipeline an in-process call runs.
PIPELINE = "ai_council_plugins.runner:_run_pipeline"

_BOOT = "from ai_council_plugins.layer_process import child_main; child_main()"
_FRAME = struct.Struct(">Q")
#: The parent's read buffer. Big enough for a chunk at once; ``readexactly`` reads past it anyway.
_STREAM_LIMIT = 1 << 22
#: The largest frame a child sends is a result's head or a chunk of rows — megabytes. A length past
#: this is not a frame but bytes that are not ours on the channel, and waiting for that many bytes
#: would be waiting forever.
_FRAME_MAX_BYTES = 1 << 30
#: A frame's body follows its length in the same write; one that does not arrive in this long means
#: the channel no longer carries frames. (Between frames there is no limit: a layer takes minutes.)
_FRAME_BODY_SECONDS = 60.0
#: How long a child that has reported the end of its run gets to exit on its own.
_EXIT_GRACE_SECONDS = 10.0
#: The ways a channel ends when the process at its other end has gone.
_CHANNEL_GONE = (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError)
#: What a result carries in rows; every other attribute crosses in its head.
_ROWS = ("nodes", "edges")

_REQUEST, _START, _COMPLETE, _ERROR, _DONE, _FAILED = "request", "start", "complete", "error", "done", "failed"
_ACK, _RESULT, _NO_RESULT = "ack", "result", "none"

_Shape = TypeVar("_Shape")


@dataclasses.dataclass(frozen=True)
class PipelineRequest:
    """What one pipeline run computes from — everything of a run that crosses into the layer process."""

    project_path: Path
    project_id: str
    languages: list[Language | str] | None = None
    layers: list[str] | None = None
    preloaded_results: dict[str, AnalysisResult] | None = None
    affected_scope: AffectedScope | None = None
    smell_exclusions: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class LayerCallbacks:
    """What a run calls around each layer — always in the caller's process, never in the layer process."""

    on_layer_start: ProgressCallback | None = None
    on_layer_complete: LayerCompleteCallback | None = None
    on_layer_error: LayerErrorCallback | None = None


class LayerProcessError(RuntimeError):
    """The layer process ended the run early: it died, or the pipeline raised outside a layer.

    Raised to the caller and never handed to ``on_layer_error``: with the process gone there is no
    pipeline left to continue, so this is the run's failure, not one layer's.
    """


class LayerCrashError(Exception):
    """One layer crashed in the layer process — what ``on_layer_error`` receives instead of the original.

    The original stays behind, because a C extension's ``BaseException`` need not pickle, and its
    traceback is in the layer process's log. ``str()`` is the original's, so a caller formatting
    ``f"Layer {display} failed: {exc}"`` writes the line it wrote when layers ran in-process.
    """

    def __init__(self, type_name: str, message: str) -> None:
        super().__init__(message)
        self.type_name = type_name


async def run_in_layer_process(
    request: PipelineRequest, callbacks: LayerCallbacks, *, pipeline: str = PIPELINE,
) -> None:
    """Compute *request* in a layer process, handing each layer to *callbacks* as it completes.

    Returns once the child has finished the run. Raises :class:`LayerProcessError` when it did not,
    re-raises whatever a callback raised, and stops the child on every way out — cancellation included.
    *pipeline* names what the child runs (``"module:function"``); only tests name another.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _BOOT,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=_STREAM_LIMIT,
    )
    async with reaped(proc):
        if proc.stdout is None or proc.stdin is None:  # pragma: no cover — PIPE was asked for
            raise LayerProcessError("the layer process started without its channel")
        link = _ParentLink(proc.stdout, proc.stdin)
        try:
            await link.send_frames(_request_frames(request, pipeline))
            await _serve(link, callbacks)
        except _CHANNEL_GONE as exc:
            raise await _died(proc, request.project_id, link.layer) from exc
        await _let_it_exit(proc)


async def _serve(link: _ParentLink, callbacks: LayerCallbacks) -> None:
    """Answer the child's messages until it reports the end of its run."""
    while True:
        message = await link.receive()
        kind = message[0]
        if kind == _DONE:
            return
        if kind == _FAILED:
            started = f" (the last layer it started was {link.layer})" if link.layer else ""
            raise LayerProcessError(
                f"the analysis pipeline failed outside a layer{started}: {message[1]}: {message[2]}",
            )
        answer = _ANSWERS.get(kind)
        if answer is None:
            raise LayerProcessError(f"the layer process sent a message nobody reads: {kind!r}")
        await answer(link, callbacks, message)


async def _answer_start(link: _ParentLink, callbacks: LayerCallbacks, message: tuple[Any, ...]) -> None:
    _, display, index, total = message
    link.layer = display
    if callbacks.on_layer_start is not None:
        await callbacks.on_layer_start(display, index, total)
    await link.send((_ACK,))


async def _answer_complete(link: _ParentLink, callbacks: LayerCallbacks, message: tuple[Any, ...]) -> None:
    _, key, display = message
    result = await link.receive_result()
    replacement = None
    if callbacks.on_layer_complete is not None and result is not None:
        replacement = await callbacks.on_layer_complete(key, display, result)
    await link.send_frames(_result_frames(replacement))


async def _answer_error(link: _ParentLink, callbacks: LayerCallbacks, message: tuple[Any, ...]) -> None:
    _, key, display, type_name, text = message
    if callbacks.on_layer_error is not None:
        await callbacks.on_layer_error(key, display, LayerCrashError(type_name, text))
    await link.send((_ACK,))


_ANSWERS: dict[str, Callable[[_ParentLink, LayerCallbacks, tuple[Any, ...]], Awaitable[None]]] = {
    _START: _answer_start,
    _COMPLETE: _answer_complete,
    _ERROR: _answer_error,
}


async def _died(proc: asyncio.subprocess.Process, project_id: str, layer: str | None) -> LayerProcessError:
    """The failure of a run whose layer process went away, named by how it went."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), _EXIT_GRACE_SECONDS)
    return LayerProcessError(
        f"the layer process of project {project_id} {_how_it_ended(proc.returncode)} while computing "
        f"{layer or 'the L0 inventory, before any numbered layer'}; the layers after it were not "
        "computed (the process's own lines in this worker's log carry the cause)",
    )


def _how_it_ended(returncode: int | None) -> str:
    if returncode is None:
        return "stopped answering"
    if returncode >= 0:
        return f"exited with code {returncode}"
    try:
        name = signal.Signals(-returncode).name
    except ValueError:
        return f"was killed by signal {-returncode}"
    hint = {
        "SIGKILL": " — what the kernel's OOM killer sends when memory runs out",
        "SIGSEGV": " — a crash in native code, whose Python stack is in this worker's log",
    }.get(name, "")
    return f"was killed by {name}{hint}"


async def _let_it_exit(proc: asyncio.subprocess.Process) -> None:
    """Give a child that finished its run the moment it needs to exit; ``reaped`` stops one that does not."""
    try:
        await asyncio.wait_for(proc.wait(), _EXIT_GRACE_SECONDS)
    except TimeoutError:
        logger.warning(
            "layer process pid %s finished its run but did not exit within %.0fs; stopping it",
            proc.pid, _EXIT_GRACE_SECONDS,
        )
        return
    if proc.returncode:
        logger.warning("layer process pid %s finished its run and exited with %s", proc.pid, proc.returncode)


class _ParentLink:
    """The parent's end of the channel: asynchronous, and it yields to its loop between chunks."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        #: The layer the child last said it started — what a death is reported against.
        self.layer: str | None = None

    async def receive(self) -> tuple[Any, ...]:
        """The next message — or :class:`LayerProcessError` when what arrives is not one."""
        return _shaped(await self._frame(), tuple)

    async def _rows(self) -> list[Any]:
        return _shaped(await self._frame(), list)

    async def _frame(self) -> object:
        (size,) = _FRAME.unpack(await self._reader.readexactly(_FRAME.size))
        if size > _FRAME_MAX_BYTES:
            raise LayerProcessError(
                f"the layer process sent a frame of {size} bytes — its channel carries bytes that are not frames",
            )
        try:
            payload = await asyncio.wait_for(self._reader.readexactly(size), _FRAME_BODY_SECONDS)
        except TimeoutError:
            raise LayerProcessError(
                f"a frame of {size} bytes from the layer process did not arrive within {_FRAME_BODY_SECONDS:.0f}s",
            ) from None
        try:
            return pickle.loads(payload)
        except Exception as exc:  # noqa: BLE001 — whatever garbage raises, the run fails with it named
            raise LayerProcessError(f"the layer process sent a frame that does not decode: {exc!r}") from exc

    async def send(self, message: tuple[Any, ...]) -> None:
        await self.send_frames(iter((_frame(message),)))

    async def send_frames(self, frames: Iterator[bytes]) -> None:
        for frame in frames:
            self._writer.write(frame)
            await self._writer.drain()

    async def receive_result(self) -> AnalysisResult | None:
        assembly = _Assembly.begin(await self.receive())
        while assembly is not None and assembly.wants_more():
            assembly.add(await self._rows())
            await asyncio.sleep(0)
        return None if assembly is None else assembly.result()


@dataclasses.dataclass
class _Assembly:
    """A result arriving in pieces: its head first, then its rows, nodes before edges."""

    kind: type[AnalysisResult]
    attributes: dict[str, Any]
    node_chunks: int
    edge_chunks: int
    nodes: list[Any] = dataclasses.field(default_factory=list)
    edges: list[Any] = dataclasses.field(default_factory=list)
    received: int = 0

    @classmethod
    def begin(cls, head: tuple[Any, ...]) -> _Assembly | None:
        if head[0] == _NO_RESULT:
            return None
        if head[0] != _RESULT:
            raise LayerProcessError(f"a {head[0]!r} message arrived where a layer result belongs")
        _, kind, attributes, node_chunks, edge_chunks = head
        return cls(kind, attributes, node_chunks, edge_chunks)

    def wants_more(self) -> bool:
        return self.received < self.node_chunks + self.edge_chunks

    def add(self, rows: list[Any]) -> None:
        (self.nodes if self.received < self.node_chunks else self.edges).extend(rows)
        self.received += 1

    def result(self) -> AnalysisResult:
        result = self.kind.__new__(self.kind)
        vars(result).update(self.attributes, nodes=self.nodes, edges=self.edges)
        return result


def _shaped(frame: object, shape: type[_Shape]) -> _Shape:
    """*frame* when it is the kind of frame that belongs here; a protocol failure when it is not."""
    if not isinstance(frame, shape):
        raise LayerProcessError(f"a {type(frame).__name__} frame arrived where a {shape.__name__} belongs")
    return frame


def _frame(message: object) -> bytes:
    payload = pickle.dumps(message, protocol=pickle.HIGHEST_PROTOCOL)
    return _FRAME.pack(len(payload)) + payload


def _result_frames(result: AnalysisResult | None) -> Iterator[bytes]:
    """*result* as frames: a head carrying every attribute but the rows, then the rows in chunks."""
    if result is None:
        yield _frame((_NO_RESULT,))
        return
    attributes = {name: value for name, value in vars(result).items() if name not in _ROWS}
    chunked = [list(range(0, len(rows), CHUNK_ROWS)) for rows in (result.nodes, result.edges)]
    yield _frame((_RESULT, type(result), attributes, len(chunked[0]), len(chunked[1])))
    for rows, starts in zip((result.nodes, result.edges), chunked, strict=True):
        for start in starts:
            yield _frame(rows[start:start + CHUNK_ROWS])


def _request_frames(request: PipelineRequest, pipeline: str) -> Iterator[bytes]:
    """*request* as frames: its fields in one, then each preloaded result as a result crosses."""
    preloaded = request.preloaded_results
    keys = None if preloaded is None else list(preloaded)
    level = logging.getLogger().getEffectiveLevel()
    yield _frame((_REQUEST, pipeline, level, dataclasses.replace(request, preloaded_results=None), keys))
    for key in keys or ():
        yield from _result_frames(preloaded[key] if preloaded is not None else None)


def child_main() -> None:
    """The layer process: read one request, compute it, report every layer, exit."""
    reader, writer = _claim_channel()
    faulthandler.enable()  # a crash in native code prints this process's Python stack to stderr
    link = _ChildLink(reader, writer)
    try:
        pipeline, request = _receive_request(link)
        asyncio.run(_load(pipeline)(request, _messages_to(link)))
    except EOFError:
        return  # the parent has gone; there is nobody left to report to
    except BaseException as exc:  # noqa: BLE001 — every way out of the run is reported to the parent
        logger.exception("the analysis pipeline failed outside a layer")
        with contextlib.suppress(OSError):
            link.send((_FAILED, type(exc).__name__, str(exc)))
        raise SystemExit(1) from None
    link.send((_DONE,))


def _claim_channel() -> tuple[BinaryIO, BinaryIO]:
    """Take fds 0 and 1 for the channel, and point this process's own stdin and stdout elsewhere.

    Otherwise a plugin's ``print`` — or a C library writing to fd 1 — would land inside a frame.
    """
    reader = os.fdopen(os.dup(0), "rb")
    writer = os.fdopen(os.dup(1), "wb")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    return reader, writer


def _receive_request(link: _ChildLink) -> tuple[str, PipelineRequest]:
    kind, pipeline, level, request, keys = link.receive()
    if kind != _REQUEST:
        raise LayerProcessError(f"the layer process expected a request and got {kind!r}")
    logging.basicConfig(level=level)
    if keys is None:
        return pipeline, request
    preloaded = {key: link.receive_result() for key in keys}
    return pipeline, dataclasses.replace(
        request, preloaded_results={key: r for key, r in preloaded.items() if r is not None},
    )


def _load(pipeline: str) -> Callable[[PipelineRequest, LayerCallbacks], Coroutine[Any, Any, object]]:
    module, _, name = pipeline.partition(":")
    return getattr(importlib.import_module(module), name)


def _messages_to(link: _ChildLink) -> LayerCallbacks:
    """Callbacks that are messages to the parent, each waiting for its answer."""

    async def start(display: str, index: int, total: int) -> None:
        link.send((_START, display, index, total))
        link.expect(_ACK)

    async def complete(key: str, display: str, result: AnalysisResult) -> AnalysisResult | None:
        link.send_frames(itertools.chain((_frame((_COMPLETE, key, display)),), _result_frames(result)))
        return link.receive_result()

    async def error(key: str, display: str, exc: BaseException) -> None:
        link.send((_ERROR, key, display, type(exc).__name__, str(exc)))
        link.expect(_ACK)

    return LayerCallbacks(start, complete, error)


class _ChildLink:
    """The child's end of the channel: blocking, since nothing else runs while it waits for the parent."""

    def __init__(self, reader: BinaryIO, writer: BinaryIO) -> None:
        self._reader = reader
        self._writer = writer

    def receive(self) -> tuple[Any, ...]:
        return _shaped(self._frame(), tuple)

    def _rows(self) -> list[Any]:
        return _shaped(self._frame(), list)

    def _frame(self) -> object:
        (size,) = _FRAME.unpack(self._read(_FRAME.size))
        return pickle.loads(self._read(size))

    def _read(self, size: int) -> bytes:
        data = self._reader.read(size)
        if len(data) < size:
            raise EOFError("the parent closed the channel")
        return data

    def send(self, message: tuple[Any, ...]) -> None:
        self.send_frames(iter((_frame(message),)))

    def send_frames(self, frames: Iterator[bytes]) -> None:
        for frame in frames:
            self._writer.write(frame)
        self._writer.flush()

    def expect(self, kind: str) -> None:
        answer = self.receive()
        if answer[0] != kind:
            raise LayerProcessError(f"the parent answered {answer[0]!r} where {kind!r} belongs")

    def receive_result(self) -> AnalysisResult | None:
        assembly = _Assembly.begin(self.receive())
        while assembly is not None and assembly.wants_more():
            assembly.add(self._rows())
        return None if assembly is None else assembly.result()
