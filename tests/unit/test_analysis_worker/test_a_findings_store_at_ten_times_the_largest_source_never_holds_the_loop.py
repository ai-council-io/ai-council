"""Replacing ten times the largest source's results never holds the worker's event loop (ADR-220).

`store_external_findings` replaces one source's findings and measures in the worker's event loop: it
reads the fqns of the findings the graph holds to delete their vectors, deletes the old nodes, writes the
new ones and vectorizes the new findings. Before ADR-220 two of its steps grew with the source in one turn
of the loop: the old fqns came in ONE reply and their point ids were computed in one pass, and every
finding and measure was built into a node in one call — 561 ms for the findings alone at ten times
(measured 2026-10-24), more with the measures beside them.

The volume is ten times `LARGEST_FINDINGS_OF_ONE_SOURCE` (7 142) and `LARGEST_MEASURES_OF_ONE_SOURCE`
(32 426): 71 420 findings and 324 260 measures, over a graph holding the previous pull — 71 420 old
findings. graph-service answers the old-fqn read as its Cypher does on Neo4j (a keyset page in fqn order)
and decodes every batch in a process of its own, as graph-service does.

What it does not see: Neo4j's cost of the cleanup (one `DETACH DELETE` of the source's old nodes), the
embedder's (vector-service), and graph-service's own loop.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import re
import uuid
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_plugins.providers import Finding, FindingCategory, Measure, Severity, SourceInfo, SourceKind
from ai_council_proto.ai_council.graph.v1 import BatchUpsertResponse, GraphServiceStub
from ai_council_proto.ai_council.vector.v1 import DeletePointsResponse, UpsertResponse
from ai_council_shared.vector_point_ids import analysis_point_id
from analysis_worker import external_findings, storage
from analysis_worker.external_findings import _OLD_FINDINGS_PAGE_ROWS, store_external_findings

from tests.graph_batch_doubles import applied_counts
from tests.graph_query_doubles import query_reply
from tests.loop_pause import worst_pause_while
from tests.scale_profile import HEADROOM, LARGEST_FINDINGS_OF_ONE_SOURCE, LARGEST_MEASURES_OF_ONE_SOURCE

PID = "x10-findings"
FINDINGS = HEADROOM * LARGEST_FINDINGS_OF_ONE_SOURCE
MEASURES = HEADROOM * LARGEST_MEASURES_OF_ONE_SOURCE
SOURCE = SourceInfo(source_id="sonarqube", name="SonarQube", kind=SourceKind.EXTERNAL, edition="community",
                    url="http://sonarqube:9000")
#: The bound ADR-216 holds a layer's handling to in the caller's loop.
WORST_PAUSE_S = 0.5
#: A page the double will build; a read asking for more is refused with the size it asked for.
_PAGE_THE_DOUBLE_BUILDS = 50_000


def _old_fqn(i: int) -> str:
    return f"{PID}::finding/sonarqube/k-OLD{i:07d}"


def _findings() -> list[Finding]:
    """A SonarQube pull as the provider hands it: a key per issue, the line's hash, a file."""
    return [
        Finding(
            source="sonarqube", rule_id="java:S3776", severity=Severity.HIGH, category=FindingCategory.CODE_SMELL,
            message=f"Refactor this method to reduce its Cognitive Complexity from {16 + i % 40} to the 15 allowed.",
            file_path=f"src/main/java/org/acme/C{i // 7}.java", line=i % 400 + 1, source_key=f"AY{i:09d}",
            hash=f"{i:032x}",
        )
        for i in range(FINDINGS)
    ]


def _measures() -> list[Measure]:
    return [
        Measure(source="sonarqube", metric_key=("ncloc", "complexity", "coverage")[i % 3], value=str(i % 997),
                file_path=f"src/main/java/org/acme/C{i // 3}.java")
        for i in range(MEASURES)
    ]


class _UnboundedReadError(Exception):
    """A read that asked for every old finding in one reply — counted, not built."""


async def _over_the_network() -> None:
    """The turn a real call gives the loop while it waits on its socket (see the ADR-219 test)."""
    await asyncio.sleep(0)


class _Graph:
    """graph-service holding the previous pull: old-fqn pages by keyset, the cleanup, batches counted."""

    def __init__(self, pool: ProcessPoolExecutor) -> None:
        self._pool = pool
        self.widest_reply = 0
        self.nodes_applied = 0

    async def query(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        await _over_the_network()
        if request.cypher != external_findings._OLD_FINDING_FQNS_CYPHER:
            return query_reply()  # the cleanup answers with nothing the store reads
        limit = re.search(r"\bLIMIT (\d+)", request.cypher)
        if "after" not in request.parameters or limit is None:
            raise _UnboundedReadError("the read named no page: graph-service would answer every old finding")
        if int(limit[1]) > _PAGE_THE_DOUBLE_BUILDS:
            raise _UnboundedReadError(f"the read asked for pages of {limit[1]} rows")
        after = request.parameters["after"]
        start = int(after.rsplit("OLD", 1)[1]) + 1 if after else 0
        rows = [{"fqn": _old_fqn(i)} for i in range(start, min(start + int(limit[1]), FINDINGS))]
        self.widest_reply = max(self.widest_reply, len(rows))
        return query_reply(*rows)

    async def batch_upsert(self, request: Any, **_kw: Any) -> BatchUpsertResponse:  # noqa: ANN401
        nodes, edges = await asyncio.get_running_loop().run_in_executor(self._pool, applied_counts, request.rows)
        self.nodes_applied += nodes
        return BatchUpsertResponse(upserted_nodes=nodes, created_edges=edges)


class _Vectors:
    """vector-service: deleted point ids remembered, upserts counted."""

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.upserted = 0

    async def delete_points(self, request: Any, **_kw: Any) -> DeletePointsResponse:  # noqa: ANN401
        await _over_the_network()
        self.deleted += request.point_ids
        return DeletePointsResponse(deleted_count=len(request.point_ids))

    async def upsert(self, request: Any, **_kw: Any) -> UpsertResponse:  # noqa: ANN401
        await _over_the_network()
        self.upserted += len(request.points)
        return UpsertResponse()


@pytest.fixture
def graph_process() -> Iterator[ProcessPoolExecutor]:
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        pool.submit(len, b"").result()  # the process is up before anything is measured
        yield pool


@pytest.mark.usefixtures("frozen_history")
@pytest.mark.asyncio
async def test_replacing_ten_times_the_largest_source_never_holds_the_loop(
    graph_process: ProcessPoolExecutor,
) -> None:
    graph, vectors = _Graph(graph_process), _Vectors()
    findings, measures = _findings(), _measures()

    def _stub(cls: type, *_a: Any, **_kw: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
        return (graph if cls is GraphServiceStub else vectors), MagicMock()

    stored: list[tuple[int, int]] = []

    async def _store() -> None:
        stored.append(await store_external_findings(PID, SOURCE, findings, measures))

    with (
        patch.object(external_findings, "create_stub", side_effect=_stub),
        patch.object(external_findings, "close_channel_safely", new=AsyncMock()),
        patch.object(storage, "create_stub", side_effect=_stub),
        patch.object(storage, "close_channel_safely", new=AsyncMock()),
    ):
        worst = await worst_pause_while(_store)

    expected_ids = {str(uuid.UUID(analysis_point_id(_old_fqn(i), "Finding"))) for i in range(FINDINGS)}
    assert len(vectors.deleted) == FINDINGS and {str(uuid.UUID(p)) for p in vectors.deleted} == expected_ids, (
        "every old finding's vector is deleted, once"
    )
    assert graph.widest_reply <= _OLD_FINDINGS_PAGE_ROWS, f"the old fqns came {graph.widest_reply} in one reply"
    assert stored[0][0] == graph.nodes_applied == 1 + FINDINGS + MEASURES, (
        f"stored {stored}, graph-service applied {graph.nodes_applied}: every node of the pull is written"
    )
    assert vectors.upserted == FINDINGS, "every new finding is vectorized"
    assert worst < WORST_PAUSE_S, (
        f"the store held the worker's event loop {worst:.2f} s at {FINDINGS + MEASURES} records"
    )
