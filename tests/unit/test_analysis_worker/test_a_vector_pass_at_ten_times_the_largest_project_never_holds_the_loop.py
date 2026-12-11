"""A vector pass at ten times the largest project never holds the worker's event loop (ADR-219).

The vector pass after the pipeline (`vectorize_project_from_graph` → `_store_vectors`) reads every
vectorizable node of a project from the graph, lists the points vector-service holds for it, embeds what
changed and deletes what is gone. Before ADR-219 it built a `VectorPoint` for EVERY node in one turn of the
loop (keycloak's L3: 90 885 points, 4.1 s on an idle host, 2026-10-23), decoded the stored hashes as one
message a point (565 ms a 10 000-point page in the worker's image) and deleted every stale point in one
request. A loop that does not turn answers no heartbeat, no gRPC call and no `/metrics` scrape.

The volume is ten times `LARGEST_VECTORIZED_NODES_IN_ONE_PROJECT` (keycloak, 112 379) — 1 123 790 nodes —
served by graph-service's and vector-service's own codecs through the bytes of their replies, with a share
of the stored hashes out of date, some points missing and some stale.

What it does not see: the embedder's own cost (vector-service), Neo4j's and Qdrant's, and a pause the
interpreter's garbage collector takes that is not the pass's allocation.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_plugins.context import NodeData
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_proto.ai_council.vector.v1 import DeletePointsResponse, UpsertResponse
from ai_council_shared.vector_collections import CODE_ELEMENTS
from ai_council_shared.vector_point_ids import analysis_point_id
from analysis_worker import storage
from analysis_worker.storage import (
    _NODE_TEXT_FIELDS,
    _VECTORIZE_PAGE_SIZE,
    _embed_text_hash,
    _point_text,
    _store_vectors,
    project_node_properties,
    vectorize_project_from_graph,
)

from tests.graph_query_doubles import query_reply
from tests.loop_pause import worst_pause_while
from tests.scale_profile import HEADROOM, LARGEST_FINDINGS_OF_ONE_SOURCE, LARGEST_VECTORIZED_NODES_IN_ONE_PROJECT
from tests.vector_hash_doubles import hash_page

PID = "x10-vectors"
NODES = HEADROOM * LARGEST_VECTORIZED_NODES_IN_ONE_PROJECT
#: A node whose stored hash is out of date, a node with no stored point, and stored points no node names.
CHANGED_EVERY = 97
MISSING_EVERY = 1_009
STALE = 4_500
#: The longest the loop may go without a turn — the bound ADR-217's layer store is held to at ten times
#: its own profile.
WORST_PAUSE_S = 0.5


def _fqn(i: int) -> str:
    # Zero-padded, so the graph's keyset order (`ORDER BY n.fqn`) is the index order.
    return f"{PID}::java_function/org.acme.C{i // 40:06d}.m{i:07d}"


def _row(i: int) -> dict[str, Any]:
    """One row as the vector page's projection returns it: every text field, NULL where absent."""
    row: dict[str, Any] = dict.fromkeys(_NODE_TEXT_FIELDS)
    row.update(fqn=_fqn(i), label="Function", name=f"m{i}", file_path=f"src/org/acme/C{i // 40}.java")
    return row


def _stored_hash(i: int) -> str:
    """The hash the pass computes for node *i* — through the pass's own text and hash."""
    row = _row(i)
    node = NodeData(fqn=row["fqn"], label="Function", properties=project_node_properties(row))
    return _embed_text_hash(_point_text(node, CODE_ELEMENTS), CODE_ELEMENTS)


def _stored_points() -> list[tuple[str, str]]:
    """What vector-service holds, as it stores ids (dashed): current, out of date, missing and stale."""
    stored: list[tuple[str, str]] = []
    for i in range(NODES):
        if i % MISSING_EVERY == 0:
            continue
        stored_id = str(uuid.UUID(analysis_point_id(_fqn(i), "Function")))
        stored.append((stored_id, "old" if i % CHANGED_EVERY == 0 else _stored_hash(i)))
    stored += [(str(uuid.UUID(int=n)), "gone") for n in range(1, STALE + 1)]
    return stored


async def _over_the_network() -> None:
    """The turn a real call gives the loop while it waits on its socket.

    A double whose coroutine never awaits completes inside the caller's turn, so a pass of 2 248 pages
    would run in ONE turn here and in thousands on a real channel — a stall the double made, measured
    first as 8.25 s before the doubles yielded.
    """
    await asyncio.sleep(0)


class _Graph:
    """graph-service answering the vector pass's keyset pages (ADR-220): every node a `Function`."""

    async def query(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        await _over_the_network()
        after = request.parameters["after"]
        start = int(after.rsplit(".m", 1)[1]) + 1 if after else 0
        return query_reply(*(_row(i) for i in range(start, min(start + _VECTORIZE_PAGE_SIZE, NODES))))


class _Vectors:
    """vector-service: pages of the stored hashes, upserts encoded as the channel would, deletes counted."""

    def __init__(self, stored: list[tuple[str, str]]) -> None:
        self._stored = stored
        self.upserted = 0
        self.deletes: list[int] = []

    async def list_point_hashes(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        await _over_the_network()
        if request.collection_name != CODE_ELEMENTS:
            return hash_page()
        start = int(request.page_offset or 0)
        end = start + request.page_size
        return hash_page(dict(self._stored[start:end]), next_page_offset=str(end) if end < len(self._stored) else "")

    async def upsert(self, request: Any, **_kw: Any) -> UpsertResponse:  # noqa: ANN401
        await _over_the_network()
        bytes(request)  # the encode the channel pays, in the caller's loop
        self.upserted += len(request.points)
        return UpsertResponse()

    async def delete_points(self, request: Any, **_kw: Any) -> DeletePointsResponse:  # noqa: ANN401
        await _over_the_network()
        self.deletes.append(len(request.point_ids))
        return DeletePointsResponse(deleted_count=len(request.point_ids))


def _expected_upserts() -> int:
    return sum(1 for i in range(NODES) if i % CHANGED_EVERY == 0 or i % MISSING_EVERY == 0)


@pytest.mark.usefixtures("frozen_history")
@pytest.mark.asyncio
async def test_a_vector_pass_at_ten_times_the_largest_project_never_holds_the_loop() -> None:
    graph, vectors = _Graph(), _Vectors(_stored_points())

    def _stub(cls: type, *_a: Any, **_kw: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
        return (graph if cls is GraphServiceStub else vectors), MagicMock()

    written: list[int] = []

    async def _pass() -> None:
        written.append(await vectorize_project_from_graph(PID))

    with (
        patch.object(storage, "create_stub", side_effect=_stub),
        patch.object(storage, "close_channel_safely", new=AsyncMock()),
    ):
        worst = await worst_pause_while(_pass)

    assert written == [vectors.upserted] and vectors.upserted == _expected_upserts(), (
        "the pass embeds exactly the nodes whose stored hash is out of date or missing"
    )
    assert sum(vectors.deletes) == STALE, "every stale point is deleted, and nothing else"
    assert len(vectors.deletes) > 1 and max(vectors.deletes) < STALE, (
        f"the stale points went in requests of {vectors.deletes}: a request grew with what was stale"
    )
    assert worst < WORST_PAUSE_S, f"the pass held the worker's event loop {worst:.2f} s at {NODES} nodes"


class _UploadCounter:
    """vector-service taking upserts without encoding them: a batch's encode is bounded by the batch (39 ms
    for 200 points in the worker's image, 2026-10-24) and is not what this test measures."""

    def __init__(self) -> None:
        self.upserted = 0

    async def upsert(self, request: Any, **_kw: Any) -> UpsertResponse:  # noqa: ANN401
        await _over_the_network()
        self.upserted += len(request.points)
        return UpsertResponse()


@pytest.mark.usefixtures("frozen_history")
@pytest.mark.asyncio
async def test_storing_ten_times_the_largest_source_s_findings_never_holds_the_loop() -> None:
    """A source's findings arrive as ONE list (`external_findings`), not in pages: the per-node pass over it
    has to give the loop its turns itself. Ten times `LARGEST_FINDINGS_OF_ONE_SOURCE` (keycloak, 7 142)."""
    findings = [
        NodeData(
            fqn=f"{PID}::finding/sonarqube/{i:07d}", label="Finding",
            properties={"message": f"Refactor this method {i}", "rule_id": "java:S3776", "file_path": f"src/C{i}.java"},
        )
        for i in range(HEADROOM * LARGEST_FINDINGS_OF_ONE_SOURCE)
    ]
    vectors = _UploadCounter()

    async def _store() -> None:
        await _store_vectors(PID, findings, full_sync=False)

    with (
        patch.object(storage, "create_stub", return_value=(vectors, MagicMock())),
        patch.object(storage, "close_channel_safely", new=AsyncMock()),
    ):
        worst = await worst_pause_while(_store)

    assert vectors.upserted == len(findings), "an incremental store sends every node it is given"
    assert worst < WORST_PAUSE_S, f"storing {len(findings)} findings held the loop {worst:.2f} s"
