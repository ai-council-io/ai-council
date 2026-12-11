"""A batch the graph did not apply is a failed write, not a quiet success.

2026-09-30 on the stand: the orchestrator was restarted onto the `rows` document (ADR-190) at
16:10Z while graph-service still ran the code that reads only the retired fields 1-2. Every ticket
write arrived at that server as an empty request, it answered "0 written" without an error, and
the sweep recorded 816 tickets as projected that the graph never received. `upsert_rows` returned
the count, and every caller but one dropped it.

The double for that server is the old request shape itself: it parses the new request the way the
old servicer did, so the test reproduces the mechanism rather than restating its result. A server
that did read the rows answers with what it wrote — `count(DISTINCT n)`, at least one node for any
non-empty batch of MERGE rows — so zero is never a write, while "fewer than sent" is the caller's
own duplicate fqns and stays the caller's to judge (review-service does).

The second half is the stamp: a row that may only set properties on a node that already exists
(`existing_only`). Matching nothing is a legitimate answer for it, so it travels in requests of its
own and the zero check never reads it.
"""

from __future__ import annotations

import json

import pytest
from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest
from ai_council_shared.graph_batch import (
    BatchNotAppliedError,
    BatchPayloadError,
    EdgeRow,
    NodeRow,
    Written,
    batch_upsert_requests,
    decode_rows,
    upsert_rows,
)
from grpclib.const import Status
from grpclib.exceptions import GRPCError

from tests.graph_batch_doubles import GraphServer as _Server
from tests.graph_batch_doubles import GraphServerBeforeAdr190 as _ServerBeforeAdr190


def _ticket(number: int, **props: str) -> NodeRow:
    return NodeRow(
        fqn=f"pid::ticket/github/{number}",
        label="Ticket",
        project_id="pid",
        properties={"external_id": str(number), "subject": f"Ticket {number}", **props},
    )


def _stamp(number: int) -> NodeRow:
    return NodeRow(
        fqn=f"pid::ticket/github/{number}",
        label="Ticket",
        project_id="pid",
        properties={"distill_state": "distilled"},
        existing_only=True,
    )


def _link(source: int, target: int) -> EdgeRow:
    return EdgeRow(
        source_fqn=f"pid::ticket/github/{source}",
        target_fqn=f"pid::ticket/github/{target}",
        edge_type="RELATES_TO",
    )


async def test_a_server_that_did_not_read_the_rows_fails_the_write() -> None:
    with pytest.raises(BatchNotAppliedError) as caught:
        await upsert_rows(_ServerBeforeAdr190(), nodes=[_ticket(22), _ticket(25), _ticket(27)])

    # Every `except GRPCError` the writers already have treats it as the failed write it is.
    assert isinstance(caught.value, GRPCError)
    assert caught.value.status is Status.UNIMPLEMENTED
    assert caught.value.sent == 3
    assert "0 of 3" in (caught.value.message or "")


async def test_the_edges_of_nodes_that_were_not_written_are_not_sent() -> None:
    server = _ServerBeforeAdr190()

    with pytest.raises(BatchNotAppliedError):
        await upsert_rows(server, nodes=[_ticket(22), _ticket(25)], edges=[_link(22, 25)])

    assert server.requests == 1


async def test_a_server_that_wrote_them_says_what_it_wrote() -> None:
    written = await upsert_rows(
        _Server(), nodes=[_ticket(22), _ticket(25)], edges=[_link(22, 25)],
    )

    assert written == Written(nodes=2, edges=1)


async def test_a_duplicate_fqn_is_reported_not_refused() -> None:
    # The caller's own collision: two rows, one node. It is a defect of the sender, and the
    # count says so to whoever judges it; refusing here would fail every analysis batch that
    # carries one (~1 870 of them on the stand since 2026-09-30).
    written = await upsert_rows(
        _Server(), nodes=[_ticket(22, subject="a"), _ticket(22, subject="b"), _ticket(25)],
    )

    assert written.nodes == 2


async def test_an_edge_only_request_is_not_judged() -> None:
    # The declared blind spot: zero edges is a legitimate answer when their ends are missing, so a
    # server that did not read the document cannot be told apart here. The node request that
    # precedes edges in every writer is where the check lands.
    written = await upsert_rows(_ServerBeforeAdr190(), edges=[_link(22, 25)])

    assert written == Written(nodes=0, edges=0)


async def test_a_stamp_on_a_node_that_is_not_there_is_not_a_failed_write() -> None:
    written = await upsert_rows(_Server(), nodes=[_stamp(22)])

    assert written == Written(nodes=0, edges=0)


async def test_a_stamp_counts_only_the_nodes_it_found() -> None:
    server = _Server(existing=("pid::ticket/github/22",))

    written = await upsert_rows(server, nodes=[_stamp(22), _stamp(25)])

    assert written.nodes == 1


def _kind(request: BatchUpsertRequest) -> str:
    nodes, edges = decode_rows(request.rows)
    if edges:
        return "edges"
    if all(node.existing_only for node in nodes):
        return "stamps"
    if not any(node.existing_only for node in nodes):
        return "nodes"
    return "MIXED"


def test_stamps_travel_alone_after_the_nodes_they_may_stamp() -> None:
    requests = batch_upsert_requests(
        nodes=[_stamp(1), _ticket(2), _stamp(3)], edges=[_link(2, 3)],
    )

    assert [_kind(request) for request in requests] == ["nodes", "stamps", "edges"]


def test_a_stamp_arrives_as_it_left_and_a_plain_row_carries_no_flag() -> None:
    (plain,) = batch_upsert_requests(nodes=[_ticket(2)])
    (stamp,) = batch_upsert_requests(nodes=[_stamp(3)])

    # A plain row is byte-for-byte what it was, so a server that predates the flag reads it.
    assert b"existing_only" not in plain.rows
    assert decode_rows(stamp.rows)[0] == [_stamp(3)]


@pytest.mark.parametrize("value", ["true", 1, None])
def test_existing_only_must_be_a_json_boolean(value: object) -> None:
    document = json.dumps(
        {"nodes": [{"fqn": "a", "label": "Ticket", "existing_only": value}]},
    ).encode()

    with pytest.raises(BatchPayloadError, match="existing_only"):
        decode_rows(document)
