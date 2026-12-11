"""The inference cache's two facts cross the servicer, and a batch without its conditions is refused.

``landed`` is a new field of ``GetBranchInferenceResponse``, and a new proto field has four places
that drop it silently (``knowledge/note/80fb7441e0614530b68becf6a756d88c``): the projection, the
row mapping, the servicer, the reader. This drives the servicer over the real domain and an
in-memory graph, so the value is asserted where it LEAVES graph-service — on the message the sweep
decodes — rather than on the domain object one hop earlier.

A batch without a recipe is refused. Every batch now vouches for the conditions its answers were
computed under; one that cannot say would store answers nobody can vouch for, which is exactly the
state the next batch has to drop.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    BranchInferenceRecord,
    GetBranchInferenceRequest,
    RecordBranchInferenceRequest,
)
from graph_service.audit import NullAuditEmitter
from grpclib.const import Status
from grpclib.exceptions import GRPCError

from tests.unit.branch_inference_store_double import InferenceGraph

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


def _servicer(graph: InferenceGraph) -> Any:  # noqa: ANN401 — the servicer's repo is structural here
    from graph_service.servicer import GraphServiceImpl

    return GraphServiceImpl(repository=graph, audit=NullAuditEmitter())  # type: ignore[arg-type]


def _batch(*, finished: bool, recipe: str = "r-1") -> RecordBranchInferenceRequest:
    return RecordBranchInferenceRequest(
        project_id=PID,
        repo_id=REPO,
        records=[BranchInferenceRecord(name="feat/x", branch_tip="t1", parent="main", hops=2)],
        finished=finished,
        default_branch="main",
        shallow=False,
        recipe=recipe,
    )


async def _read(graph: InferenceGraph) -> Any:  # noqa: ANN401
    return await _servicer(graph).get_branch_inference(
        GetBranchInferenceRequest(project_id=PID, repo_id=REPO),
    )


async def test_a_landed_pass_reads_back_as_landed() -> None:
    graph = InferenceGraph()
    await _servicer(graph).record_branch_inference(_batch(finished=True))

    resp = await _read(graph)

    assert resp.recorded is True
    assert resp.landed is True
    assert resp.recipe == "r-1"
    assert [(r.name, r.parent, r.hops) for r in resp.records] == [("feat/x", "main", 2)]


async def test_a_mid_pass_batch_reads_back_as_vouched_for_and_not_landed() -> None:
    """What makes a killed pass worth something: its answers come back WITH the conditions they
    were computed under, so the next pass can reuse them — and without a claim on the graph."""
    graph = InferenceGraph()
    await _servicer(graph).record_branch_inference(_batch(finished=False))

    resp = await _read(graph)

    assert resp.recorded is True
    assert resp.landed is False
    assert [r.name for r in resp.records] == ["feat/x"]


async def test_the_pass_numbers_come_back_as_they_were_written() -> None:
    """``answered_at`` and ``tip_since`` are what let the next pass read a stopped pass's records
    correctly — a hop that dropped them would turn every answer into "no answer" (0), silently:
    the sweep would re-infer everything and report nothing wrong."""
    graph = InferenceGraph()
    batch = _batch(finished=False)
    batch.records = [
        BranchInferenceRecord(
            name="feat/x", branch_tip="t1", parent="main", hops=2, answered_at=3, tip_since=2,
        ),
        BranchInferenceRecord(name="feat/y", branch_tip="t2", tip_since=3),
    ]
    await _servicer(graph).record_branch_inference(batch)

    resp = await _read(graph)

    assert [(r.name, r.answered_at, r.tip_since) for r in resp.records] == [
        ("feat/x", 3, 2), ("feat/y", 0, 3),
    ]


async def test_a_batch_without_a_recipe_is_refused_and_writes_nothing() -> None:
    graph = InferenceGraph()

    with pytest.raises(GRPCError) as refused:
        await _servicer(graph).record_branch_inference(_batch(finished=False, recipe=""))

    assert refused.value.status == Status.INVALID_ARGUMENT
    assert "recipe" in str(refused.value.message)
    assert graph.statements == [], "a refused batch must not touch the cache"
