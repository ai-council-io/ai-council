"""A review's result is written in bounded parts, and the line's state LAST (ADR-169).

`GraphReviewStateWriter.store` sent every node of a run in ONE `BatchUpsert` — one gRPC message and
one Neo4j transaction. At ten times big-crm's largest run that is 2 700 unit results, up to 5 970
findings and the state: ~9 000 nodes, megabytes of properties, one transaction's heap (ADR-168
measured what one oversized write does to graph-service and Neo4j: a minute deaf, then out of
heap). Now:

* nodes go in parts of at most `REVIEW_STATE_WRITE_CHUNK`;
* the `ReviewState` node goes ALONE and LAST: it is what says "this line was reviewed", so a write
  that stops part-way must never have written it — the line then keeps its previous state, and
  the run says only N of M landed;
* two nodes sharing an address are refused BEFORE anything is written. graph-service counts
  DISTINCT nodes per request, which caught a collision inside one request; a collision across two
  parts would pass that count, so the writer checks the whole run itself.
"""

from __future__ import annotations

from typing import TypedDict

import pytest
from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest, BatchUpsertResponse
from ai_council_shared.graph_batch import NodeRow, decode_rows
from review_service.domain.persist import (
    FINDING_LABEL,
    STATE_LABEL,
    UNIT_LABEL,
    OverlayNode,
    compose_run,
)
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.reply import MAX_FINDINGS
from review_service.domain.unit_identity import DiffFile, Fingerprint, select_units
from review_service.graph_writer import REVIEW_STATE_WRITE_CHUNK, GraphReviewStateWriter

from tests.scale_profile import BIG_CRM, HEADROOM


def _sent_nodes(request: BatchUpsertRequest) -> list[NodeRow]:
    """The nodes a request carries, read by the decoder graph-service itself uses."""
    return decode_rows(request.rows)[0]


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks against
    EVERY keyword parameter of the callee, so the day `compose_run` took a mapping
    (`rechecked_because`) this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": "pid", "repo_id": "repo", "branch": "PROJ-10387"}


def _state_node() -> OverlayNode:
    """The state node as the REAL composer writes it, so its label is the producer's."""
    units = select_units([DiffFile(operation="modified", path="src/a.py")])
    ledger = Ledger(units)
    for unit in units:
        ledger.record(unit.key, Outcome.CHECKED)
    nodes = compose_run(
        reach=None, **_LINE, incarnation="1", ledger=ledger,
        fingerprints={u.key: Fingerprint(value="fp") for u in units},
    )
    [state] = [n for n in nodes if n.label == STATE_LABEL]
    return state


def _run(units: int, findings: int) -> list[OverlayNode]:
    return [
        *(OverlayNode(fqn=f"u{i}", label=UNIT_LABEL, properties={"path": f"src/f{i}.py"})
          for i in range(units)),
        *(OverlayNode(fqn=f"f{i}", label=FINDING_LABEL, properties={"comment": "x" * 200})
          for i in range(findings)),
        _state_node(),
    ]


class _Graph:
    def __init__(self, *, fail_at: int | None = None, short_at: int | None = None) -> None:
        self.requests: list[BatchUpsertRequest] = []
        self._fail_at = fail_at
        self._short_at = short_at

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        index = len(self.requests)
        self.requests.append(request)
        if index == self._fail_at:
            raise RuntimeError("graph-service restarted")
        landed = len(_sent_nodes(request)) - (1 if index == self._short_at else 0)
        return BatchUpsertResponse(upserted_nodes=landed, created_edges=0)


_UNITS = BIG_CRM.review_files * HEADROOM
_FINDINGS = BIG_CRM.review_calls * MAX_FINDINGS * HEADROOM


def test_the_state_node_is_the_composers() -> None:
    assert _state_node().label == STATE_LABEL


@pytest.mark.asyncio
async def test_ten_times_the_largest_run_goes_in_parts_with_the_state_last() -> None:
    nodes = _run(_UNITS, _FINDINGS)
    graph = _Graph()

    outcome = await GraphReviewStateWriter(graph).store(**_LINE, nodes=nodes)  # type: ignore[arg-type]

    assert outcome.stored is True
    assert outcome.written == len(nodes)
    sizes = [len(_sent_nodes(r)) for r in graph.requests]
    assert len(sizes) > 1
    assert max(sizes) <= REVIEW_STATE_WRITE_CHUNK
    labels = [[n.label for n in _sent_nodes(r)] for r in graph.requests]
    assert labels[-1] == [STATE_LABEL], "the state must go alone and last"
    assert all(STATE_LABEL not in part for part in labels[:-1])


@pytest.mark.asyncio
async def test_a_part_that_fails_leaves_the_state_unwritten() -> None:
    nodes = _run(2500, 0)
    graph = _Graph(fail_at=1)

    outcome = await GraphReviewStateWriter(graph).store(**_LINE, nodes=nodes)  # type: ignore[arg-type]

    assert outcome.stored is False
    assert outcome.written == REVIEW_STATE_WRITE_CHUNK
    assert "graph-service restarted" in outcome.reason
    assert all(STATE_LABEL not in [n.label for n in _sent_nodes(r)] for r in graph.requests)


@pytest.mark.asyncio
async def test_a_part_that_lands_short_stops_before_the_state() -> None:
    nodes = _run(2500, 0)
    graph = _Graph(short_at=0)

    outcome = await GraphReviewStateWriter(graph).store(**_LINE, nodes=nodes)  # type: ignore[arg-type]

    assert outcome.stored is False
    assert len(graph.requests) == 1
    assert "must not be reported as reviewed" in outcome.reason


@pytest.mark.asyncio
async def test_two_nodes_at_one_address_in_different_parts_are_refused_before_writing() -> None:
    nodes = _run(1500, 0)
    nodes.insert(1400, OverlayNode(fqn="u3", label=UNIT_LABEL, properties={"path": "again"}))
    graph = _Graph()

    outcome = await GraphReviewStateWriter(graph).store(**_LINE, nodes=nodes)  # type: ignore[arg-type]

    assert graph.requests == []
    assert outcome.stored is False
    assert "u3" in outcome.reason
