"""Every read of a ticket's body writes its graph node; the fingerprint decides only distillation.

Two paths read a ticket from the tracker and did NOT write its node, both on the belief that "the
node already exists": the tier-2 hit (the body hashes as stored, only `updated_on` moved) and the
re-arm of a record still `pending`. On the stand that belief was false for 816 records — their
nodes had never been written (the 2026-09-30 batch-write skew) — and both paths kept them
invisible: the Tickets page did not list them, and the distiller, which reads the NODE, got 404.

Projection is cheap and idempotent (MERGE of what the tracker just said); distillation is an agent
run. So the body read writes the node, and the fingerprint keeps its one job: whether to distil.
The control is the tier-1 skip, which reads nothing and writes nothing.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from orchestrator_service.activities.ticket_source_poll import sync_ticket_source

from tests.graph_batch_doubles import GraphServer
from tests.unit.test_orchestrator.test_ticket_source_poll import (
    _SOURCE,
    _full_ticket,
    _install,
    _stored,
    _stored_pending,
    _summary,
)


def _projected(server: GraphServer, fqn: str) -> list[dict[str, str]]:
    """The full projections of `fqn` the sweep sent — rows that MERGE, carrying the body."""
    return [
        dict(node.properties) for node in server.nodes
        if node.fqn == fqn and node.label == "Ticket" and not node.existing_only
    ]


async def test_a_tier_two_hit_writes_the_node_and_keeps_the_distillation(monkeypatch) -> None:  # noqa: ANN001
    source = replace(_SOURCE, sync_cursor=datetime.fromtimestamp(800, tz=UTC).isoformat())
    stored = _stored(
        "55", "sha-body", 800, distill_status="distilled",
        graph_fqn="proj-1::ticket/github/55", knowledge_fqn="k-55",
    )

    async def get_ticket(req):  # noqa: ANN001, ANN202
        return MagicMock(found=True, ticket=_full_ticket(req.external_id, "sha-body", 900))

    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=[_summary("55", "rev:900", 900)], stored=[stored],
        get_ticket=AsyncMock(side_effect=get_ticket),
    )
    server = GraphServer()
    graph_stub.batch_upsert = AsyncMock(side_effect=server.batch_upsert)

    result = await sync_ticket_source(source)

    (node,) = _projected(server, "proj-1::ticket/github/55")
    assert node["subject"] == "Ticket 55", "the node carries the body the tracker just gave"
    # The fingerprint still decides distillation: same body, no agent run, record kept distilled.
    assert result.distillable == []
    rec = state_stub.upsert_ticket_record.call_args.args[0].record
    assert (rec.distill_status, rec.knowledge_fqn, rec.updated_on.seconds) == ("distilled", "k-55", 900)


async def test_a_pending_ticket_rearmed_for_distillation_gets_its_node_first(monkeypatch) -> None:  # noqa: ANN001
    stored = _stored_pending("p", "fp-p", "proj-1::ticket/github/p", updated=100)

    async def get_ticket(req):  # noqa: ANN001, ANN202
        return MagicMock(found=True, ticket=_full_ticket(req.external_id, "fp-p", 100))

    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=[_summary("p", "rev:100", 100)], stored=[stored],
        get_ticket=AsyncMock(side_effect=get_ticket),
    )
    server = GraphServer()
    graph_stub.batch_upsert = AsyncMock(side_effect=server.batch_upsert)

    result = await sync_ticket_source(_SOURCE)

    assert [item.external_id for item in result.distillable] == ["p"]
    (node,) = _projected(server, "proj-1::ticket/github/p")
    assert node["subject"] == "Ticket p"
    # Same body: the record is not rewritten — a re-arm that is not a change must not reset what
    # the record says about the ticket (its error, its reading) on the way.
    state_stub.upsert_ticket_record.assert_not_awaited()


async def test_control_a_tier_one_skip_reads_nothing_and_writes_nothing(monkeypatch) -> None:  # noqa: ANN001
    get_ticket = AsyncMock()
    _, _, graph_stub = _install(
        monkeypatch, summaries=[_summary("a", "rev:100", 100)], stored=[_stored("a", "fp-a", 100)],
        get_ticket=get_ticket,
    )
    server = GraphServer()
    graph_stub.batch_upsert = AsyncMock(side_effect=server.batch_upsert)

    await sync_ticket_source(_SOURCE)

    get_ticket.assert_not_awaited()
    assert _projected(server, "proj-1::ticket/github/a") == []
