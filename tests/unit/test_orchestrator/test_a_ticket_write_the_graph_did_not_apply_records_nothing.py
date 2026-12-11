"""A ticket the graph did not write is not recorded as written (the 2026-09-30 skew).

The sweep's discipline is "graph node first, then the record" (ADR-056 §3): the record's
fingerprint is the watermark that tells later sweeps the projection exists. On the stand the
orchestrator ran the ADR-190 `rows` document against a graph-service that did not read it from
16:10Z to 20:49Z; the server answered "0 written", the sweep took that for success, and 816 tickets
got a record and no node. Every later sweep then skipped them as unchanged, and the distiller,
which reads the node, got 404 on each — at ~$0.15 a batch.

The graph double here is the old server itself (`tests/graph_batch_doubles.py`), so the test sees
exactly what the sweep saw. The control is the same sweep against the current server.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from orchestrator_service.activities.ticket_source_poll import TicketSourceToPoll, sync_ticket_source
from orchestrator_service.ticket_graph import build_ticket_graph

from tests.graph_batch_doubles import GraphServer, GraphServerBeforeAdr190
from tests.unit.test_orchestrator.test_ticket_source_poll import (
    _SOURCE,
    _full_ticket,
    _install,
    _summary,
)

_CURSOR = 50


def _source() -> TicketSourceToPoll:
    return replace(_SOURCE, sync_cursor=datetime.fromtimestamp(_CURSOR, tz=UTC).isoformat())


def _get_ticket() -> AsyncMock:
    async def get_ticket(req):  # noqa: ANN001, ANN202
        return MagicMock(found=True, ticket=_full_ticket(req.external_id, "fp-22", 100))

    return AsyncMock(side_effect=get_ticket)


async def test_a_ticket_the_graph_did_not_write_gets_no_record(monkeypatch) -> None:  # noqa: ANN001
    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=[_summary("22", "rev:100", 100)], stored=[], get_ticket=_get_ticket(),
    )
    graph_stub.batch_upsert = AsyncMock(side_effect=GraphServerBeforeAdr190().batch_upsert)

    result = await sync_ticket_source(_source())

    # The record is the watermark that lied: without it the next sweep fetches the ticket again.
    state_stub.upsert_ticket_record.assert_not_awaited()
    assert result.tickets_written == 0
    assert result.tickets_failed == 1
    assert result.distillable == [], "nothing the graph does not hold goes to the distiller"
    assert result.status == "PARTIAL"
    (error,) = result.errors
    assert error.startswith("22: graph write:")
    # The count is the projection's own node rows, read off the builder that makes them.
    projected, _ = build_ticket_graph(
        _SOURCE.project_id, _SOURCE.provider, _SOURCE.provider, _SOURCE.base_url,
        _full_ticket("22", "fp-22", 100),
    )
    assert f"wrote 0 of {len(projected)} node row(s)" in error
    # The journal row a person reads names the cause, not a bare failure.
    (journal,) = state_stub.record_ticket_ingest_run.call_args_list
    assert (journal.args[0].run.external_id, journal.args[0].run.status) == ("22", "failed")
    assert "did not read" in journal.args[0].run.error
    # And the cursor does not cross the ticket that failed.
    state_stub.update_ticket_source_cursor.assert_not_awaited()


async def test_control_the_same_sweep_against_the_current_server_records_it(monkeypatch) -> None:  # noqa: ANN001
    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=[_summary("22", "rev:100", 100)], stored=[], get_ticket=_get_ticket(),
    )
    server = GraphServer()
    graph_stub.batch_upsert = AsyncMock(side_effect=server.batch_upsert)

    result = await sync_ticket_source(_source())

    assert result.tickets_written == 1
    assert result.errors == []
    state_stub.upsert_ticket_record.assert_awaited_once()
    assert "proj-1::ticket/github/22" in server.existing
