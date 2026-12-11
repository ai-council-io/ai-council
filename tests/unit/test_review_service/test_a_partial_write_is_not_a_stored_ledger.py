"""The write side, and the counts it exists to read.

`BatchUpsertResponse` carried nothing until 2026-09-01: a write that landed
everything and one that landed nothing were byte-identical to the caller. The
counts were added so this module could tell them apart, and a store that ignored
them would put the field straight back into the state it was fixed out of.

**The discriminating fixture writes FEWER rows than it was given.** On equal
counts a store that reported `len(nodes)` — the input restated as a result, which
is precisely what the old log did — agrees with one that reads the response, and
every other assertion here passes over the defect.

**What the node count can and cannot prove is asserted too**, because the honest
limit is easy to lose. `BATCH_UPSERT_NODES` is `UNWIND … MERGE … RETURN count(n)`
and MERGE yields one node per row, so on nodes the ratio only separates "the write
executed" from "the servicer skipped it". The edge count is the one that varies
with the graph. A reader who trusts `written == requested` as proof that the
ledger is correct has over-read it, and this file says so out loud rather than
leaving it to the tracker.
"""

from __future__ import annotations

from typing import TypedDict

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
)
from ai_council_shared.graph_batch import NodeRow, decode_rows
from review_service.domain.persist import OverlayNode, compose_run
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.unit_identity import (
    DiffFile,
    Fingerprint,
    select_units,
)
from review_service.graph_writer import GraphReviewStateWriter, StoreOutcome


def _sent_nodes(request: BatchUpsertRequest) -> list[NodeRow]:
    """The nodes a request carries, read by the decoder graph-service itself uses."""
    return decode_rows(request.rows)[0]


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks
    against EVERY keyword parameter of the callee, so the day `store` grew `retire`
    this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}


class _Graph:
    """A graph-service stub that writes FEWER rows than it is handed."""

    def __init__(self, written: int | None = None,
                 failure: Exception | None = None) -> None:
        self._written = written
        self._failure = failure
        self.requests: list[BatchUpsertRequest] = []

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        self.requests.append(request)
        if self._failure is not None:
            raise self._failure
        landed = len(_sent_nodes(request)) if self._written is None else self._written
        return BatchUpsertResponse(upserted_nodes=landed, created_edges=0)


def _nodes(count: int = 3) -> tuple[OverlayNode, ...]:
    """Real composed nodes, not hand-built ones.

    Derived from the writer so a property `compose_run` stops emitting fails
    here rather than in production — a fixture standing in for another
    component's output is checked against that output.
    """
    units = select_units([
        DiffFile(operation="modified", path=f"src/f{i}.py") for i in range(count)
    ])
    ledger = Ledger(units)
    prints = {u.key: Fingerprint(value=f"fp-{u.key.path}") for u in units}
    for unit in units:
        ledger.record(unit.key, Outcome.CHECKED)
    return compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)


# --- the discriminating input ------------------------------------------------


@pytest.mark.asyncio
async def test_a_partial_write_is_not_reported_as_stored() -> None:
    """Asked four, wrote one.

    A store reporting `len(nodes)` passes the happy-path test below, because
    there the two agree. Only a fixture whose counts DIFFER separates "what the
    graph did" from "what we sent it".
    """
    nodes = _nodes(3)
    writer = GraphReviewStateWriter(_Graph(written=1))  # type: ignore[arg-type]

    outcome = await writer.store(**_LINE, nodes=nodes)

    assert outcome.stored is False
    assert (outcome.written, outcome.requested) == (1, len(nodes))
    assert "must not be reported as reviewed" in outcome.reason


@pytest.mark.asyncio
async def test_a_complete_write_is_stored() -> None:
    nodes = _nodes(3)
    writer = GraphReviewStateWriter(_Graph())  # type: ignore[arg-type]

    outcome = await writer.store(**_LINE, nodes=nodes)

    assert outcome.stored is True
    assert outcome.reason == ""
    assert outcome.written == len(nodes)


@pytest.mark.asyncio
async def test_a_failed_write_reports_the_cause_and_zero() -> None:
    """The other failure, and it must not share a spelling with the first: "wrote
    nothing because there was nothing" and "wrote nothing because the call failed"
    are the same number and opposite facts."""
    graph = _Graph(failure=RuntimeError("neo4j refused the write"))
    writer = GraphReviewStateWriter(graph)  # type: ignore[arg-type]

    outcome = await writer.store(**_LINE, nodes=_nodes(2))

    assert outcome.stored is False
    assert outcome.written == 0
    assert "neo4j refused the write" in outcome.reason


def test_stored_is_not_written_above_zero() -> None:
    """The property a plausible implementation gets wrong.

    A run whose selection was empty writes one state node and nothing else; a run
    that lost half its units also writes something. `written > 0` calls both a
    success, and only the second is a defect.
    """
    assert StoreOutcome(requested=4, written=2).stored is False
    assert StoreOutcome(requested=0, written=0).stored is True
    assert StoreOutcome(requested=1, written=1, reason="boom").stored is False


# --- the request is addressed where it belongs -------------------------------


@pytest.mark.asyncio
async def test_every_node_is_written_under_the_overlay_scope() -> None:
    """Never the base project.

    A review state under the base id would be visible to every reader of the
    project and would outlive the line it describes — `author_finding` composes
    its scope for the same reason, and D3 is what the alternative cost.
    """
    graph = _Graph()
    await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        **_LINE, nodes=_nodes(2))

    sent = _sent_nodes(graph.requests[0])
    assert sent, "nothing was sent"
    assert {n.project_id for n in sent} == {"pid::overlay/branch/repo/feat/x"}
    assert all(n.project_id != "pid" for n in sent)


@pytest.mark.asyncio
async def test_the_composed_labels_and_properties_survive_the_hop() -> None:
    """A property dropped between the composer and the wire is a property the
    sweep and the reader will not find — the field-loss shape, on the write
    side."""
    nodes = _nodes(2)
    graph = _Graph()
    await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        **_LINE, nodes=nodes)

    # Across every part: the state goes alone and last since ADR-169.
    sent = {n.fqn: n for request in graph.requests for n in _sent_nodes(request)}
    assert set(sent) == {n.fqn for n in nodes}
    for node in nodes:
        assert sent[node.fqn].label == node.label
        assert dict(sent[node.fqn].properties) == node.properties


@pytest.mark.asyncio
async def test_nothing_to_store_sends_no_request() -> None:
    """An empty compose is not a failure and not a no-op worth hiding: the caller
    gets zero-of-zero, which `stored` reads as complete, and the graph is never
    called."""
    graph = _Graph()

    outcome = await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        **_LINE, nodes=())

    assert outcome.stored is True
    assert (outcome.requested, outcome.written) == (0, 0)
    assert graph.requests == []


# --- the honest limit of the node count --------------------------------------


def test_the_node_ratio_is_documented_as_near_tautological() -> None:
    """Asserted on the docstring, because the limit is what stops over-reading.

    `BATCH_UPSERT_NODES` is `UNWIND … MERGE … RETURN count(n)`, so on nodes the
    ratio only separates "the write executed" from "the servicer skipped it".
    A reader who takes `written == requested` as proof the ledger is correct has
    over-read it, and the place that must say so is the module they are reading —
    not a tracker row they will never open.
    """
    import review_service.graph_writer as module

    doc = module.__doc__ or ""
    assert "TAUTOLOG" in doc.upper()
    assert "created_edges" in doc, (
        "the docstring names only the weak count; the one that varies with the "
        "graph is the edge count, and a reader needs both to weigh either"
    )
