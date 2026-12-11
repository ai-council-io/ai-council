"""graph-service's servicer behind a real grpclib server in a process of its own, and a probe of its loop.

For a test that must measure what graph-service's event loop does while somebody writes to it
(ADR-190). The server gets its own PROCESS, not a thread: in one interpreter the sender and the
server share one GIL and one garbage collector, and the sender's collections over 8 000 nodes held
a thread-hosted server's loop 107–251 ms (measured 2026-09-30) — a stall production, where they
are two processes, does not have.

What the probe reports is the CPU time of the longest single step the server's loop ran — one
callback, one task step: `time.thread_time()` around `asyncio.events.Handle._run`, which is how
the loop runs everything it runs. That is the time every other caller waited behind it. CPU time,
not the wall clock, because a wall-clock probe on a machine running other sessions' work
(load average 20 on 16 cores, measured while writing this) reports the time the OS gave the
process no core — noise that is the same for the broken code and the fixed one. A garbage
collection inside a step is charged to that step, as it is in production, and one full collection
is run as a step of its own at the end of every window, because whether the collector's own
thresholds bring one inside a given window is chance.

The store behind the servicer is either a counter (`CountingStore`, when Neo4j is not what is
measured) or the real repository on a Neo4j the caller names.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import multiprocessing
import time
from typing import Any
from unittest.mock import patch

from tests.free_port import free_port


class CountingStore:
    """Neo4j's place: counts what it is handed, never waits on anything."""

    def __init__(self) -> None:
        self.nodes = 0
        self.edges = 0

    async def batch_upsert(self, label: str, nodes: list[dict[str, Any]]) -> int:
        _ = label
        self.nodes += len(nodes)
        return len(nodes)

    async def batch_create_edges(self, rel_type: str, edges: list[dict[str, Any]]) -> int:
        _ = rel_type
        self.edges += len(edges)
        return len(edges)


def _time_every_step() -> list[float]:
    """From now on, record the CPU time of the longest step this thread's event loop runs."""
    run = asyncio.events.Handle._run
    longest = [0.0]

    def timed(handle: asyncio.events.Handle) -> None:
        started = time.thread_time()
        try:
            run(handle)
        finally:
            longest[0] = max(longest[0], time.thread_time() - started)

    asyncio.events.Handle._run = timed  # type: ignore[method-assign]
    return longest


async def _accepting(port: int) -> None:
    for _ in range(500):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.01)
            continue
        writer.close()
        await writer.wait_closed()
        return
    raise RuntimeError(f"graph-service's servicer never accepted a connection on {port}")


async def _serve_and_watch(
    port: int, neo4j_url: str, ready: Any, stop: Any, results: Any,  # noqa: ANN401 — multiprocessing primitives
) -> None:
    from ai_council_shared.grpc_server import serve_grpc
    from graph_service.errors import neo4j_to_grpc
    from graph_service.servicer import GraphServiceImpl

    repository = None
    if neo4j_url:
        from graph_service.repository import Neo4jRepository
        from neo4j import AsyncGraphDatabase

        repository = Neo4jRepository(
            driver=AsyncGraphDatabase.driver(neo4j_url, auth=("neo4j", "password")),
        )
    store: Any = repository if repository is not None else CountingStore()
    # Started the way graph-service's `main` starts it: `serve_grpc`, with the Neo4j error mapping.
    serving = asyncio.create_task(serve_grpc(
        [GraphServiceImpl(store)], host="127.0.0.1", port=port, exception_mapper=neo4j_to_grpc,
    ))
    await _accepting(port)
    longest = _time_every_step()
    ready.set()
    while not stop.is_set():
        await asyncio.sleep(0.01)
    # One full collection, run as a step of the loop and timed like every other step. When one
    # falls inside the window is up to the collector's thresholds — some runs meet none — so it is
    # run once on purpose: what it costs here is what it costs whenever it does fall.
    asyncio.get_running_loop().call_soon(gc.collect)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    counted = (store.nodes, store.edges) if isinstance(store, CountingStore) else (-1, -1)
    results.put((longest[0], *counted))
    serving.cancel()
    with contextlib.suppress(asyncio.CancelledError, TimeoutError):
        await asyncio.wait_for(serving, 5)
    if repository is not None:
        await repository.close()


def _graph_service_process(
    port: int, neo4j_url: str, ready: Any, stop: Any, results: Any,  # noqa: ANN401 — multiprocessing primitives
) -> None:
    with patch("graph_service.repository.settings") as settings:
        settings.neo4j_database = "neo4j"
        asyncio.run(_serve_and_watch(port, neo4j_url, ready, stop, results))


class GraphServiceProcess:
    """The servicer behind a real grpclib server, in a process nothing else shares."""

    def __init__(self, *, neo4j_url: str = "") -> None:
        context = multiprocessing.get_context("spawn")
        self.port = free_port()
        self._ready = context.Event()
        self._stop = context.Event()
        self._results = context.Queue()
        self._process = context.Process(
            target=_graph_service_process,
            args=(self.port, neo4j_url, self._ready, self._stop, self._results),
            daemon=True,
        )

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    def __enter__(self) -> GraphServiceProcess:
        self._process.start()
        assert self._ready.wait(60), "graph-service's servicer did not start in its own process"
        return self

    def finish(self) -> tuple[float, int, int]:
        """Stop the probe: the longest stall it saw, and what a `CountingStore` was handed.

        The counts are -1 behind the real repository — ask Neo4j instead.
        """
        self._stop.set()
        return self._results.get(timeout=60)

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._process.join(30)
        if self._process.is_alive():
            self._process.kill()
