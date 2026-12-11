"""A layer read back at ten times the largest never holds the worker's event loop (ADR-220).

`load_layer_result` reads a stored layer back — for a run that resumes or runs a layer alone, and the
whole of L8 after an incremental store — in the worker's event loop. Before ADR-220 each half came in
ONE reply: keycloak's L3 was 118 MB of nodes and 172 MB of edges, the loop stood 8.6 s while they were
built, and the read took 171 s (2026-10-24). A loop that does not turn answers no heartbeat, no gRPC
call and no `/metrics` scrape.

The volume is ten times `LARGEST_LAYER_READ_BACK` (keycloak's L3: 104 443 nodes, 359 959 edges) —
1 044 430 nodes and 3 600 790 edges in the stored shape (`tests.layer_read_doubles`). graph-service is a
double that pages them as the page's Cypher does on Neo4j and builds each reply in a process of its own,
as graph-service does; the read parses the reply's bytes, decodes it and builds the layer's rows.

What it does not see:

* The layer held whole. The test streams the pages `_load_nodes` / `_load_edges` collect and keeps
  none of them: the collected layer at ten times is several gigabytes, in the worker and again in the
  layer process that computes on it, and a garbage collection over a heap that size is a pause of its
  own. The read does not cause that — the computation needs the layer whole — and this does not bound it.
* Neo4j's cost per page: that the pages seek the index in its order instead of sorting the rest of the
  project is `tests/integration/test_a_layer_reads_back_whole_a_page_at_a_time_neo4j.py`.
* graph-service's own loop, which encodes each page.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import re
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from analysis_worker import storage
from analysis_worker.storage import _LAYER_PAGE_ROWS, _edge_pages, _node_pages

from tests import layer_read_doubles as layer
from tests.loop_pause import worst_pause_while
from tests.scale_profile import HEADROOM, LARGEST_LAYER_READ_BACK

#: The bound ADR-216 holds a layer's handling to in the caller's loop.
WORST_PAUSE_S = 0.5
#: A page the double will build. A read asking for more is refused with the size it asked for: building
#: a reply of a whole layer at ten times would cost the test gigabytes to say what one number says.
_PAGE_THE_DOUBLE_BUILDS = 50_000


class _UnboundedReadError(Exception):
    """A read that asked for the whole layer in one reply — what graph-service would send is counted, not built."""


class _Graph:
    """graph-service paging the layer, each reply built in its own process; the widest reply is counted."""

    def __init__(self, pool: ProcessPoolExecutor) -> None:
        self._pool = pool
        self.widest_reply = 0

    async def query(self, request: Any, **_kw: Any) -> QueryResponse:  # noqa: ANN401
        limit = re.search(r"\bLIMIT (\d+)", request.cypher)
        if "after" not in request.parameters or limit is None:
            raise _UnboundedReadError("the read named no page: graph-service would answer the whole layer")
        if int(limit[1]) > _PAGE_THE_DOUBLE_BUILDS:
            raise _UnboundedReadError(f"the read asked for pages of {limit[1]} rows")
        half = "nodes" if request.cypher == storage._LOAD_NODES_CYPHER else "edges"
        raw, rows = await asyncio.get_running_loop().run_in_executor(
            self._pool, layer.page, half, request.parameters["after"], int(limit[1]),
        )
        self.widest_reply = max(self.widest_reply, rows)
        return QueryResponse().parse(raw)


@pytest.fixture
def graph_process() -> Iterator[ProcessPoolExecutor]:
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        pool.submit(layer.page, "nodes", "", 1).result()  # the process is up before anything is measured
        yield pool


@pytest.mark.usefixtures("frozen_history")
@pytest.mark.asyncio
async def test_a_layer_read_at_ten_times_the_largest_never_holds_the_loop(graph_process: ProcessPoolExecutor) -> None:
    assert HEADROOM * LARGEST_LAYER_READ_BACK.nodes == layer.NODES
    graph = _Graph(graph_process)
    seen = {"nodes": 0, "twins": 0, "edges": 0}

    async def _read() -> None:
        last = ""
        async for page in _node_pages(layer.PID, ["Class", "Function"]):
            assert page[0].fqn > last, "a page repeats a key of the page before"
            last = max(node.fqn for node in page)
            seen["nodes"] += len(page)
            seen["twins"] += sum(1 for node in page if node.label == "Class")
        last = ""
        async for edge_page in _edge_pages(layer.PID, ["CALLS"]):
            assert edge_page[0].source_fqn > last, "a page repeats a source of the page before"
            last = max(edge.source_fqn for edge in edge_page)
            seen["edges"] += len(edge_page)

    with (
        patch.object(storage, "create_stub", side_effect=lambda *_a, **_kw: (graph, MagicMock())),
        patch.object(storage, "close_channel_safely", new=AsyncMock()),
    ):
        worst = await worst_pause_while(_read)

    twins = len(range(0, layer.NODES, layer.TWIN_EVERY))
    assert seen["twins"] == twins and seen["nodes"] == layer.NODES + twins, (
        f"{seen}: every node of the layer arrives once, twins with their key"
    )
    assert seen["edges"] == sum(layer.calls(i) for i in range(layer.NODES)) >= layer.EDGES, (
        f"{seen}: every edge arrives once"
    )
    assert graph.widest_reply <= _LAYER_PAGE_ROWS + layer.WIDEST, (
        f"a reply carried {graph.widest_reply} rows: more than a page and the rest of its last key"
    )
    assert worst < WORST_PAUSE_S, f"the read held the worker's event loop {worst:.2f} s at {layer.NODES} nodes"
