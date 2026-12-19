"""End-to-end-ish tests for the ticket-source sync activity (ADR-056).

Drives ``sync_ticket_source`` with the three gRPC boundaries (ticketing-service,
state-service, graph-service) mocked, asserting the full pull → diff →
batch_upsert → watermark/journal path and its edge cases: unchanged (skipped, no
graph write), new, changed, deleted (GetTicket not found → mark stale), and one
ticket erroring mid-loop (errors-as-data — the others still process). Also covers
the degraded listing path and the cursor high-water-mark logic.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.ticketing.v1 import Ticket
from ai_council_shared.agent_job_contract import TICKET_DISTILL_JOB
from ai_council_shared.graph_batch import EdgeRow, NodeRow, decode_rows
from grpclib import GRPCError
from grpclib.const import Status
from orchestrator_service.activities import ticket_source_poll as mod
from orchestrator_service.activities.ticket_source_poll import (
    TicketSourceToPoll,
    _next_cursor,
    advance_ticket_distill,
    mint_ticket_distill_token,
    record_ticket_distill_run,
    sync_ticket_source,
)
from orchestrator_service.config import settings
from ticketing_service.github import GitHubIssuesAdapter

from tests.graph_batch_doubles import GraphServer

#: The reading these GitHub tickets are read with, from the producer rather than restated:
#: ticketing-service puts it on every listing and ticket (ADR-173), and a record written by
#: it is one the sweep does not read again.
_READING = GitHubIssuesAdapter.reading_version

_SOURCE = TicketSourceToPoll(
    source_id="bind-1",
    project_id="proj-1",
    owner_id="owner-1",
    provider="github",
    base_url="https://api.github.com",
    project_identifier="myproj",
    sync_cursor="",
)



def _sent(graph_stub: Any) -> tuple[list[NodeRow], list[EdgeRow]]:  # noqa: ANN401
    """Every node and edge the code under test sent to graph-service, read the way graph-service
    reads them (ADR-190): nodes and edges travel in separate requests, so a count of requests is
    not a count of writes."""
    nodes: list[NodeRow] = []
    edges: list[EdgeRow] = []
    for call in graph_stub.batch_upsert.await_args_list:
        sent_nodes, sent_edges = decode_rows(call.args[0].rows)
        nodes.extend(sent_nodes)
        edges.extend(sent_edges)
    return nodes, edges

def _summary(external_id: str, fingerprint: str, updated: int) -> MagicMock:
    # ``fingerprint`` here stands for the provider CHEAP marker the listing carries
    # (Redmine's adapter emits ``rev:<updated_on>``), which the tier-1 diff deliberately does
    # NOT use — the change signal is ``updated_on``. It is set only to prove the diff
    # never keys on it.
    s = MagicMock()
    s.external_id = external_id
    s.subject = f"Ticket {external_id}"
    s.fingerprint = fingerprint
    s.updated_on = MagicMock(seconds=updated)
    return s


def _stored(
    external_id: str,
    fingerprint: str,
    updated: int = 0,
    *,
    distill_status: str = "distilled",
    graph_fqn: str = "",
    knowledge_fqn: str = "",
    distilled_at: int | None = None,
) -> MagicMock:
    """A stored ``ticket_record`` watermark: the AUTHORITATIVE content-hash in
    ``fingerprint`` plus the ``updated_on`` the last sync persisted (the tier-1
    key). ``updated == 0`` ⇒ no watermark yet (``updated_on`` unset), so tier 1 will
    not skip and the detail fetch + content-hash decides. Defaults to ``distilled``
    with an empty ``graph_fqn`` so the pending re-arm and the graph reconcile ignore
    it unless a test opts in. A distilled record was distilled NOW unless the test says
    when — every distilled row carries the instant (``advance_ticket_distill`` writes it)."""
    r = MagicMock()
    r.source_id = _SOURCE.source_id
    r.external_id = external_id
    r.fingerprint = fingerprint
    r.subject = f"Ticket {external_id}"
    r.updated_on = MagicMock(seconds=updated) if updated else None
    r.distill_status = distill_status
    r.distill_error = ""
    r.graph_fqn = graph_fqn
    r.knowledge_fqn = knowledge_fqn
    r.reading_version = _READING
    if distilled_at is None and distill_status == "distilled":
        distilled_at = int(time.time())
    r.last_distilled_at = Timestamp(seconds=distilled_at) if distilled_at else None
    return r


def _stored_pending(
    external_id: str, fingerprint: str, graph_fqn: str = "", updated: int = 0,
) -> MagicMock:
    r = _stored(
        external_id, fingerprint, updated,
        distill_status="pending", graph_fqn=graph_fqn,
    )
    return r


def _full_ticket(external_id: str, fingerprint: str, updated: int) -> Ticket:
    return Ticket(
        external_id=external_id,
        subject=f"Ticket {external_id}",
        status="New",
        fingerprint=fingerprint,
        updated_on=Timestamp(seconds=updated),
        web_url=f"https://github.com/o/r/issues/{external_id}",
        relations=[],
        reading_version=_READING,
    )


def _state_records(stored: list[MagicMock]):  # noqa: ANN202 — two async fakes
    """``ListTicketRecords`` / ``ListSharedDistillNotes`` answering as state-service does.

    The filters, the order (oldest ``updated_on`` first, a row without one first of all,
    then ``external_id``) and the limit mirror ``StateRepository.list_ticket_records``,
    whose own behaviour is pinned on a real PostgreSQL in
    ``tests/integration/test_a_ticket_source_is_read_by_slices_postgres.py``. A fake that
    returned every record for every question would let a sweep that reads the whole
    source pass as one that reads a slice.
    """

    async def list_ticket_records(req):  # noqa: ANN001, ANN202
        rows = [r for r in stored if r.source_id == req.source_id]
        if req.external_ids:
            wanted = set(req.external_ids)
            rows = [r for r in rows if r.external_id in wanted]
        if req.distill_status:
            rows = [r for r in rows if r.distill_status == req.distill_status]
        if req.distilled_since is not None and req.distilled_since.seconds:
            rows = [
                r for r in rows
                if r.last_distilled_at is not None
                and r.last_distilled_at.seconds >= req.distilled_since.seconds
            ]
        if req.read_before_version > 0:
            rows = [
                r for r in rows
                if r.reading_version < req.read_before_version and r.distill_status != "stale"
            ]
        rows.sort(key=lambda r: (r.updated_on.seconds if r.updated_on else -1, r.external_id))
        if req.limit > 0:
            rows = rows[:req.limit]
        return MagicMock(records=rows)

    async def list_shared_distill_notes(req):  # noqa: ANN001, ANN202
        distilled = [
            r for r in stored
            if r.source_id == req.source_id and r.distill_status == "distilled"
            and r.knowledge_fqn
        ]
        counts: dict[str, int] = {}
        for r in distilled:
            counts[r.knowledge_fqn] = counts.get(r.knowledge_fqn, 0) + 1
        shared = [r for r in distilled if counts[r.knowledge_fqn] > 1]
        shared.sort(key=lambda r: (r.knowledge_fqn, r.external_id))
        return MagicMock(records=shared)

    return list_ticket_records, list_shared_distill_notes


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    summaries: list[MagicMock],
    stored: list[MagicMock],
    get_ticket: AsyncMock,
    list_exc: BaseException | None = None,
    scanned: int = 0,
) -> tuple[MagicMock, MagicMock, MagicMock]:
    ticket_stub = MagicMock()
    if list_exc is not None:
        ticket_stub.list_changed_tickets = AsyncMock(side_effect=list_exc)
    else:
        ticket_stub.list_changed_tickets = AsyncMock(
            return_value=MagicMock(
                tickets=summaries, scanned_through=Timestamp(seconds=scanned),
                reading_version=_READING,
            ),
        )
    ticket_stub.get_ticket = get_ticket

    state_stub = MagicMock()
    list_records, list_shared = _state_records(stored)
    state_stub.list_ticket_records = AsyncMock(side_effect=list_records)
    state_stub.list_shared_distill_notes = AsyncMock(side_effect=list_shared)
    state_stub.upsert_ticket_record = AsyncMock()
    state_stub.mark_ticket_records_stale = AsyncMock(
        return_value=MagicMock(marked=1),
    )
    state_stub.record_ticket_ingest_run = AsyncMock()
    state_stub.update_ticket_source_cursor = AsyncMock()
    state_stub.set_project_ticket_source_poll_status = AsyncMock()

    graph_stub = MagicMock()
    # Answers as graph-service does (`tests/graph_batch_doubles.py`): a bare AsyncMock answered
    # every write with a MagicMock count, which no check of "what was written" could read.
    graph_stub.batch_upsert = AsyncMock(side_effect=GraphServer().batch_upsert)
    # The sweep also reconciles the derived ticket→code links (AF-69) and the distilled
    # notes' provenance (AF-68) — same shape as the `distill_state` reconcile beside it.
    graph_stub.reconcile_ticket_mentions = AsyncMock()
    # AF-148. Default: every sampled ticket resolves to code, i.e. a HEALTHY binding, so
    # the pre-existing tests keep measuring what they were written to measure. A fake that
    # returned nothing would put every one of them on the warning path by accident.
    graph_stub.get_ticket_code_links = AsyncMock(
        return_value=SimpleNamespace(
            json_payload=json.dumps(
                {"diagnosis": {"1": {"reason": "linked", "links": 3}}},
            ),
        ),
    )

    def fake_create_stub(stub_cls, _host, **_kw: object):  # noqa: ANN001, ANN202
        name = stub_cls.__name__
        if "Ticketing" in name:
            return ticket_stub, MagicMock()
        if "Graph" in name:
            return graph_stub, MagicMock()
        return state_stub, MagicMock()

    monkeypatch.setattr(mod, "create_stub", fake_create_stub)
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())
    return ticket_stub, state_stub, graph_stub


@pytest.mark.asyncio
async def test_full_diff_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unchanged skipped, new + changed written, deleted marked stale, one erroring
    collected — and the others still process."""
    summaries = [
        _summary("same", "rev:100", 100),   # updated_on unchanged → tier-1 skip
        _summary("new", "rev:200", 200),    # new → written
        _summary("chg", "rev:300", 300),    # updated_on moved + body differs → written
        _summary("del", "rev:400", 400),    # deleted → stale
        _summary("err", "rev:500", 500),    # GetTicket raises → collected
    ]
    stored = [
        # updated_on matches the listing (100) → skipped before any fetch.
        _stored("same", "fp-same", 100),
        # updated_on moved (250 → 300) so tier 1 passes; stored body hash differs
        # from the fetched "fp-chg" so tier 2 treats it as a real change.
        _stored("chg", "fp-old", 250),
        _stored("del", "fp-old-del", 350),
    ]

    async def fake_get_ticket(req):  # noqa: ANN001, ANN202
        ext = req.external_id
        if ext == "err":
            raise GRPCError(Status.INTERNAL, "graph engine boom")
        if ext == "del":
            return MagicMock(found=False, ticket=None)
        # ``fp-<ext>`` matches the summary fingerprint so the record upsert
        # persists the same watermark the listing advertised.
        return MagicMock(found=True, ticket=_full_ticket(ext, f"fp-{ext}", 0))

    get_ticket = AsyncMock(side_effect=fake_get_ticket)
    ticket_stub, state_stub, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=stored, get_ticket=get_ticket,
    )

    result = await sync_ticket_source(_SOURCE)

    # Outcome tallies.
    assert result.tickets_seen == 5
    assert result.tickets_skipped == 1
    assert result.tickets_written == 2
    assert result.tickets_stale == 1
    assert result.tickets_failed == 1
    assert result.ok is False
    assert result.status == "PARTIAL"
    assert any("err" in e for e in result.errors)

    # GetTicket NOT called for the unchanged ticket (diffed out before fetch).
    fetched = {c.args[0].external_id for c in get_ticket.call_args_list}
    assert fetched == {"new", "chg", "del", "err"}

    # Graph write only for the two real, fetched tickets → 2 nodes + 2 edges calls.
    assert graph_stub.batch_upsert.await_count == 4
    # Deleted ticket marked stale (kept, not deleted).
    state_stub.mark_ticket_records_stale.assert_awaited_once()
    stale_req = state_stub.mark_ticket_records_stale.call_args.args[0]
    assert stale_req.external_ids == ["del"]
    # Watermark advanced for the two written tickets only.
    assert state_stub.upsert_ticket_record.await_count == 2
    upserted = {
        c.args[0].record.external_id
        for c in state_stub.upsert_ticket_record.call_args_list
    }
    assert upserted == {"new", "chg"}
    # Journal rows for the exceptional outcomes (stale + failed), not successes.
    journaled = {
        (c.args[0].run.external_id, c.args[0].run.status)
        for c in state_stub.record_ticket_ingest_run.call_args_list
    }
    assert journaled == {("del", "skipped"), ("err", "failed")}

    # Cursor advanced to the high-water mark BELOW the failure (500) → 400.
    state_stub.update_ticket_source_cursor.assert_awaited_once()
    cursor_arg = state_stub.update_ticket_source_cursor.call_args.args[0].cursor
    assert cursor_arg == datetime.fromtimestamp(400, tz=UTC).isoformat()

    # Poll status stamped PARTIAL at the end.
    status_req = state_stub.set_project_ticket_source_poll_status.call_args.args[0]
    assert status_req.status == "PARTIAL"

    # Distillable = exactly the two written tickets this sweep, carrying the
    # watermark fields (fingerprint / graph_fqn) the workflow re-supplies on the
    # post-distill upsert. Skipped/stale/failed tickets are NOT distillable.
    distillable = {i.external_id: i for i in result.distillable}
    assert set(distillable) == {"new", "chg"}
    assert distillable["new"].fingerprint == "fp-new"
    assert distillable["new"].graph_fqn.endswith("ticket/github/new")
    assert distillable["new"].subject == "Ticket new"


@pytest.mark.asyncio
async def test_all_success_advances_cursor_to_max(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [
        _summary("a", "fp-a", 100),
        _summary("b", "fp-b", 250),
    ]

    async def fake_get_ticket(req):  # noqa: ANN001, ANN202
        return MagicMock(
            found=True,
            ticket=_full_ticket(req.external_id, f"fp-{req.external_id}", 0),
        )

    _, state_stub, graph_stub = _install(
        monkeypatch,
        summaries=summaries,
        stored=[],
        get_ticket=AsyncMock(side_effect=fake_get_ticket),
    )

    result = await sync_ticket_source(_SOURCE)

    assert result.ok is True
    assert result.status == "OK"
    assert result.tickets_written == 2
    assert graph_stub.batch_upsert.await_count == 4
    cursor_arg = state_stub.update_ticket_source_cursor.call_args.args[0].cursor
    assert cursor_arg == datetime.fromtimestamp(250, tz=UTC).isoformat()
    # No exceptional outcomes → nothing journaled.
    state_stub.record_ticket_ingest_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_unchanged_only_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [_summary("a", "rev:100", 100)]
    stored = [_stored("a", "fp-a", 100)]
    get_ticket = AsyncMock()
    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=stored, get_ticket=get_ticket,
    )

    result = await sync_ticket_source(_SOURCE)

    assert result.tickets_skipped == 1
    assert result.tickets_written == 0
    get_ticket.assert_not_awaited()
    graph_stub.batch_upsert.assert_not_awaited()
    state_stub.upsert_ticket_record.assert_not_awaited()
    # Nothing changed AND nothing failed → cursor may still advance past the
    # already-processed ticket (100).
    state_stub.update_ticket_source_cursor.assert_awaited_once()


@pytest.mark.asyncio
async def test_boundary_ticket_at_cursor_is_not_redistilled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (the reported bug): a fully-synced, already-``distilled`` ticket
    whose ``updated_on`` sits exactly on the ``sync_cursor`` is re-listed on every
    sweep (the ``since`` filter is inclusive), but MUST NOT be re-fetched or
    re-distilled — its ``updated_on`` has not moved.

    Before the fix the tier-1 diff compared the stored ``ticket_content_hash``
    against the summary's ``rev:<updated_on>`` marker (two vocabularies that never
    match), so the boundary ticket fell through and re-ran the LLM every poll."""
    boundary = 1_753_083_638  # the cursor sits exactly here
    source = replace(
        _SOURCE, sync_cursor=datetime.fromtimestamp(boundary, tz=UTC).isoformat(),
    )
    summaries = [_summary("10486", f"rev:{boundary}", boundary)]
    stored = [_stored("10486", "sha-content-hash", boundary, distill_status="distilled")]
    get_ticket = AsyncMock()
    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=stored, get_ticket=get_ticket,
    )

    result = await sync_ticket_source(source)

    assert result.tickets_skipped == 1
    assert result.tickets_written == 0
    # The crux: no detail fetch, no graph write, no watermark rewrite, and nothing
    # handed to the distill agent — the LLM never runs for an unchanged ticket.
    get_ticket.assert_not_awaited()
    graph_stub.batch_upsert.assert_not_awaited()
    state_stub.upsert_ticket_record.assert_not_awaited()
    assert result.distillable == []
    # Cursor stays put (candidate == current) — no redundant write.
    state_stub.update_ticket_source_cursor.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_a_refresh_outside_the_reconcile_window_preserves_only_the_same_body(
    monkeypatch: pytest.MonkeyPatch, changed: bool,
) -> None:
    now = int(time.time())
    old = now - int(mod._RECONCILE_WINDOW.total_seconds()) * 2
    fqn = "proj-1::ticket/github/55"
    record = _stored("55", "body", old, graph_fqn=fqn, knowledge_fqn="k-55", distilled_at=old)
    ticket = _full_ticket("55", "changed" if changed else "body", now)
    _, state, graph = _install(
        monkeypatch, summaries=[_summary("55", f"rev:{now}", now)], stored=[record],
        get_ticket=AsyncMock(return_value=MagicMock(found=True, ticket=ticket)),
    )
    result = await sync_ticket_source(_SOURCE)
    assert result.ok and len(result.distillable) == int(changed)
    written = state.upsert_ticket_record.await_args.args[0].record
    nodes, edges = _sent(graph)
    [node] = [n for n in nodes if n.fqn == fqn]
    assert not node.existing_only and node.properties["subject"] == "Ticket 55"
    assert node.properties["distill_state"] == written.distill_status == ("pending" if changed else "distilled")
    assert node.properties.get("knowledge_fqn", "") == written.knowledge_fqn == ("" if changed else "k-55")
    links = [(e.source_fqn, e.target_fqn) for e in edges if e.edge_type == "DISTILLED_FROM"]
    assert links == ([] if changed else [("k-55", fqn)])


@pytest.mark.asyncio
async def test_updated_on_moved_but_body_unchanged_bumps_watermark_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tier 2: ``updated_on`` moved (so tier 1 lets it through and we fetch the
    detail) but the body hashes identically to the stored watermark → the ticket is
    NOT re-distilled; its node is written from the body just read (the record is no
    proof the node exists — 2026-09-30), and only its ``updated_on`` watermark
    advances so the next sweep's tier 1 skips it. The content hash, not
    ``updated_on``, is the final re-distill authority (ADR-056)."""
    source = replace(
        _SOURCE, sync_cursor=datetime.fromtimestamp(800, tz=UTC).isoformat(),
    )
    summaries = [_summary("55", "rev:900", 900)]  # updated_on 800 → 900
    stored = [
        _stored(
            "55", "sha-body", 800,
            distill_status="distilled",
            graph_fqn="proj-1::ticket/github/55",
            knowledge_fqn="k-55",
        ),
    ]

    async def fake_get_ticket(req):  # noqa: ANN001, ANN202
        # Same content hash as stored → body unchanged despite the updated_on bump.
        return MagicMock(
            found=True, ticket=_full_ticket(req.external_id, "sha-body", 900),
        )

    get_ticket = AsyncMock(side_effect=fake_get_ticket)
    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=stored, get_ticket=get_ticket,
    )

    result = await sync_ticket_source(source)

    assert result.tickets_skipped == 1
    assert result.tickets_written == 0
    # Detail WAS fetched (tier 1 passed on the moved updated_on)...
    get_ticket.assert_awaited_once()
    # ...but the body was unchanged: no re-distill.
    assert result.distillable == []
    # Two graph writes reach this ticket: its node, projected from the body just read, and the
    # end-of-sweep stamp of the distilled record — a stamp that sets only the state.
    nodes, _ = _sent(graph_stub)
    projected = [n for n in nodes if n.fqn == "proj-1::ticket/github/55" and not n.existing_only]
    assert [n.properties["subject"] for n in projected] == ["Ticket 55"]
    assert [(n.fqn, sorted(n.properties)) for n in nodes if n.existing_only] == [
        ("proj-1::ticket/github/55", ["distill_state", "knowledge_fqn", "project_id"]),
    ]
    # Watermark bumped: updated_on advanced, distill_status/knowledge_fqn preserved
    # (NOT reset to pending, which would re-arm the LLM).
    state_stub.upsert_ticket_record.assert_awaited_once()
    rec = state_stub.upsert_ticket_record.call_args.args[0].record
    assert rec.updated_on.seconds == 900
    assert rec.distill_status == "distilled"
    assert rec.fingerprint == "sha-body"
    assert rec.knowledge_fqn == "k-55"
    # Next sweep's tier 1 now skips it (updated_on matches) → the fetch stops too.
    cursor_arg = state_stub.update_ticket_source_cursor.call_args.args[0].cursor
    assert cursor_arg == datetime.fromtimestamp(900, tz=UTC).isoformat()


@pytest.mark.asyncio
async def test_pending_ticket_is_rearmed_for_distill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ticket that did NOT change this sweep but whose record is still
    ``pending`` (a prior distill failed/timed out) is re-fetched and re-armed as
    distillable — otherwise its already-stored fingerprint makes the diff skip it
    forever and it never retries. This is the fix for a stuck backlog."""
    # "p" is unchanged in the listing (updated_on matches stored) → skipped by the
    # tier-1 diff, yet its record is still pending, so the re-arm must pick it up.
    summaries = [_summary("p", "rev:100", 100)]
    stored = [_stored_pending("p", "fp-p", "proj-1::ticket/github/p", updated=100)]

    async def fake_get_ticket(req):  # noqa: ANN001, ANN202
        return MagicMock(
            found=True, ticket=_full_ticket(req.external_id, "fp-p", 100),
        )

    get_ticket = AsyncMock(side_effect=fake_get_ticket)
    _, state_stub, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=stored, get_ticket=get_ticket,
    )

    result = await sync_ticket_source(_SOURCE)

    # Diff-skipped (unchanged): not counted as written, and the record is not rewritten —
    # but its node IS written from the re-fetched body before the ticket is handed on: the
    # distiller reads the node, and a pending record is no proof it exists (2026-09-30).
    assert result.tickets_skipped == 1
    assert result.tickets_written == 0
    nodes, _ = _sent(graph_stub)
    assert [n.fqn for n in nodes if n.label == "Ticket" and not n.existing_only] == [
        "proj-1::ticket/github/p",
    ]
    state_stub.upsert_ticket_record.assert_not_awaited()
    # And re-armed so the batched distill retries it.
    assert [i.external_id for i in result.distillable] == ["p"]
    assert result.distillable[0].graph_fqn == "proj-1::ticket/github/p"
    assert get_ticket.await_count == 1
    assert get_ticket.call_args.args[0].external_id == "p"
    # Re-arm alone must not mark it stale (it still exists upstream).
    state_stub.mark_ticket_records_stale.assert_not_awaited()


@pytest.mark.asyncio
async def test_pending_ticket_gone_upstream_marked_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A still-pending ticket that 404s on re-fetch (deleted upstream) is marked
    stale so it drops out of the pending set — not re-fetched every sweep, and
    never re-armed as distillable."""
    fqn = "proj-1::ticket/github/gone"
    stored = [_stored_pending("gone", "fp-gone", graph_fqn=fqn)]
    get_ticket = AsyncMock(return_value=MagicMock(found=False, ticket=None))
    _, state_stub, graph = _install(
        monkeypatch, summaries=[], stored=stored, get_ticket=get_ticket,
    )

    result = await sync_ticket_source(_SOURCE)

    assert result.distillable == []
    get_ticket.assert_awaited_once()
    state_stub.mark_ticket_records_stale.assert_awaited_once()
    stale_req = state_stub.mark_ticket_records_stale.call_args.args[0]
    assert stale_req.external_ids == ["gone"]
    [stamp], edges = _sent(graph)
    assert stamp.fqn == fqn and stamp.existing_only and not edges
    assert stamp.properties["distill_state"] == "stale"


@pytest.mark.asyncio
async def test_a_reappearing_ticket_leaves_stale_even_when_its_body_and_date_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _stored("55", "body", 100, distill_status="stale")
    _, state, graph = _install(
        monkeypatch, summaries=[_summary("55", "rev:100", 100)], stored=[record],
        get_ticket=AsyncMock(return_value=MagicMock(found=True, ticket=_full_ticket("55", "body", 100))),
    )
    result = await sync_ticket_source(_SOURCE)
    assert [item.external_id for item in result.distillable] == ["55"]
    assert state.upsert_ticket_record.await_args.args[0].record.distill_status == "pending"
    assert any(n.properties.get("distill_state") == "pending" for n in _sent(graph)[0])


@pytest.mark.asyncio
async def test_graph_distill_state_reconciled_from_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every sweep re-asserts the graph ``:Ticket.distill_state`` from the Postgres
    records, so a node showing ``pending`` in the graph while its record is
    ``distilled`` (Postgres advanced but the forward graph write was missed) is
    healed — one idempotent batch over the distilled records, other props untouched."""
    # Two UNCHANGED tickets (updated_on matches) → no per-ticket graph writes; both
    # records are already ``distilled`` with a graph_fqn → they get reconciled.
    d1 = _stored(
        "a", "fp-a", 100, graph_fqn="proj-1::ticket/github/a", knowledge_fqn="k-a",
    )
    d2 = _stored(
        "b", "fp-b", 200, graph_fqn="proj-1::ticket/github/b", knowledge_fqn="",
    )
    summaries = [_summary("a", "rev:100", 100), _summary("b", "rev:200", 200)]
    _, _, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=[d1, d2], get_ticket=AsyncMock(),
    )

    result = await sync_ticket_source(_SOURCE)

    # Both unchanged → nothing written per-ticket; the ONLY graph call is the
    # reconcile batch carrying both distilled nodes.
    assert result.tickets_skipped == 2
    assert result.tickets_written == 0
    nodes, edges = _sent(graph_stub)
    assert {n.fqn: n.properties["distill_state"] for n in nodes} == {
        "proj-1::ticket/github/a": "distilled",
        "proj-1::ticket/github/b": "distilled",
    }
    # A stamp, never a MERGE: a ticket whose node is missing must not come back as a husk.
    assert all(n.existing_only for n in nodes)
    # DISTILLED_FROM edge only for the record that carries a knowledge_fqn (a, not b).
    assert [(e.source_fqn, e.target_fqn) for e in edges] == [
        ("k-a", "proj-1::ticket/github/a"),
    ]


@pytest.mark.asyncio
async def test_ticket_code_links_are_reconciled_every_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AF-69: the derived `(Ticket)-[:MENTIONS]->(code)` set is asserted, not accumulated.

    The sweep owns it for the same reason it owns `distill_state`: both are denormalised
    facts about the same nodes, and a reconcile that nobody calls is a reconcile that
    never converges. Project-scoped — the derivation is per project, not per ticket.
    """
    stored = _stored(
        "a", "fp-a", 100, graph_fqn="proj-1::ticket/github/a", knowledge_fqn="k-a",
    )
    _, _, graph_stub = _install(
        monkeypatch,
        summaries=[_summary("a", "rev:100", 100)],
        stored=[stored],
        get_ticket=AsyncMock(),
    )

    await sync_ticket_source(_SOURCE)

    graph_stub.reconcile_ticket_mentions.assert_awaited_once()
    assert graph_stub.reconcile_ticket_mentions.call_args.args[0].project_id == "proj-1"


@pytest.mark.asyncio
async def test_a_failed_link_reconcile_does_not_sink_the_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Best-effort, and the control case is the test above: it really is called.

    A derived set that could not be refreshed this hour is refreshed the next one, which
    is only true because the reconcile asserts rather than increments. Losing the tickets
    the sweep just pulled to a bookkeeping failure would not be recoverable that way.
    """
    stored = _stored(
        "a", "fp-a", 100, graph_fqn="proj-1::ticket/github/a", knowledge_fqn="k-a",
    )
    _, _, graph_stub = _install(
        monkeypatch,
        summaries=[_summary("a", "rev:100", 100)],
        stored=[stored],
        get_ticket=AsyncMock(),
    )
    graph_stub.reconcile_ticket_mentions = AsyncMock(
        side_effect=GRPCError(Status.UNAVAILABLE, "graph-service is down"),
    )

    result = await sync_ticket_source(_SOURCE)

    assert result.tickets_skipped == 1
    assert result.errors == []


@pytest.mark.asyncio
async def test_listing_failure_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    _, state_stub, graph_stub = _install(
        monkeypatch,
        summaries=[],
        stored=[],
        get_ticket=AsyncMock(),
        list_exc=GRPCError(Status.UNAVAILABLE, "instance down"),
    )

    result = await sync_ticket_source(_SOURCE)

    assert result.ok is False
    assert result.status == "UNREACHABLE"
    assert "instance down" in result.errors[0]
    graph_stub.batch_upsert.assert_not_awaited()
    state_stub.update_ticket_source_cursor.assert_not_awaited()
    status_req = state_stub.set_project_ticket_source_poll_status.call_args.args[0]
    assert status_req.status == "UNREACHABLE"


@pytest.mark.parametrize(
    ("grpc_status", "poll_status"),
    [
        # 2026-09-18: Redmine answered 404 for a project name that is not an identifier,
        # and the badge read "Unreachable" beside a message saying the project does not
        # exist. The badge is the first thing an operator reads, so it must agree.
        (Status.NOT_FOUND, "NOT_FOUND"),
        (Status.UNAUTHENTICATED, "UNAUTHORIZED"),
        (Status.PERMISSION_DENIED, "FORBIDDEN"),
        (Status.UNAVAILABLE, "UNREACHABLE"),
        (Status.DEADLINE_EXCEEDED, "UNREACHABLE"),
        (Status.UNKNOWN, "UNREACHABLE"),
    ],
)
@pytest.mark.asyncio
async def test_a_listing_failure_is_badged_by_what_the_source_answered(
    monkeypatch: pytest.MonkeyPatch, grpc_status: Status, poll_status: str,
) -> None:
    sentence = f"what ticketing-service said for {grpc_status.name}"
    _, state_stub, _ = _install(
        monkeypatch,
        summaries=[],
        stored=[],
        get_ticket=AsyncMock(),
        list_exc=GRPCError(grpc_status, sentence),
    )

    result = await sync_ticket_source(_SOURCE)

    assert result.ok is False
    assert result.status == poll_status
    status_req = state_stub.set_project_ticket_source_poll_status.call_args.args[0]
    assert status_req.status == poll_status
    assert status_req.error == sentence


def _patch_state_stub(monkeypatch: pytest.MonkeyPatch, state_stub: MagicMock) -> None:
    monkeypatch.setattr(
        mod,
        "create_stub",
        # `**_kw` so the fake accepts the derived transport deadline the module now passes.
        # Swallowing it here is safe: `test_activity_budget_deadlines.py` asserts the
        # deadline against a create_stub that RECORDS its kwargs, so the two fakes divide
        # the work rather than both pretending to check it.
        lambda _cls, _host, **_kw: (state_stub, MagicMock()),
    )
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())


_SECRET = "deployment-jwt-secret-at-least-32-bytes!!"


@pytest.mark.asyncio
async def test_mint_distill_token_resolves_role_and_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Resolved AS the binding owner: role from GetUser, company from GetProject
    # (state-service untouched — no owner_role/company_id in the poll listing).
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    state_stub = MagicMock()
    state_stub.get_user = AsyncMock(
        return_value=MagicMock(user=MagicMock(role="admin", email="owner@example.com")),
    )
    state_stub.get_project = AsyncMock(
        return_value=MagicMock(project=MagicMock(company_id="comp-7")),
    )
    _patch_state_stub(monkeypatch, state_stub)

    tok = await mint_ticket_distill_token("owner-9", "proj-1")
    claims = jwt.decode(tok, _SECRET, algorithms=["HS256"])
    assert claims["sub"] == "owner-9"
    assert claims["role"] == "admin"
    assert claims["company_id"] == "comp-7"
    assert claims["type"] == "session"
    # Which job spoke, and for whom — what an impediment report is signed with. Without
    # them the page signed ten distillation reports with the owner's bare user id.
    assert claims["job"] == TICKET_DISTILL_JOB
    assert claims["email"] == "owner@example.com"
    # The distill agent runs host-side in a fresh mkdtemp with no hooks, so it can
    # never satisfy the branch refusal. Without this claim every store_knowledge it
    # makes is refused with advice it cannot follow, and agents were measured
    # following it into whatever real repository they could find (2026-09-08).
    assert claims["treeless"] is True
    assert state_stub.get_user.call_args.args[0].id == "owner-9"
    assert state_stub.get_project.call_args.args[0].id == "proj-1"


@pytest.mark.asyncio
async def test_mint_distill_token_defaults_role_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    state_stub = MagicMock()
    state_stub.get_user = AsyncMock(
        return_value=MagicMock(user=MagicMock(role="", email="")),
    )
    state_stub.get_project = AsyncMock(
        return_value=MagicMock(project=MagicMock(company_id="")),
    )
    _patch_state_stub(monkeypatch, state_stub)

    tok = await mint_ticket_distill_token("owner-9", "proj-1")
    claims = jwt.decode(tok, _SECRET, algorithms=["HS256"])
    assert claims["role"] == "user"  # empty role falls back to "user"


@pytest.mark.asyncio
async def test_mint_distill_token_empty_without_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No secret ⇒ empty token ⇒ the host distill fails closed (no state calls).
    monkeypatch.setattr(settings, "jwt_secret", "")
    state_stub = MagicMock()
    state_stub.get_user = AsyncMock()
    _patch_state_stub(monkeypatch, state_stub)
    assert await mint_ticket_distill_token("owner-9", "proj-1") == ""
    state_stub.get_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_mint_distill_token_empty_on_resolve_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Identity unresolvable (owner deleted mid-sweep) ⇒ fail closed rather than
    # mint a token with no role/company that the gateway would then 404.
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    state_stub = MagicMock()
    state_stub.get_user = AsyncMock(
        side_effect=GRPCError(Status.NOT_FOUND, "no such user"),
    )
    state_stub.get_project = AsyncMock()
    _patch_state_stub(monkeypatch, state_stub)
    assert await mint_ticket_distill_token("gone", "proj-1") == ""


@pytest.mark.asyncio
async def test_advance_ticket_distill_resupplies_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Stamping "distilled" must NOT wipe the fingerprint/graph_fqn the sync wrote
    # (UpsertTicketRecord replaces the whole row), AND must flip the graph node's
    # denormalised distill_state (the UI reads the graph, not Postgres).
    stub = MagicMock()
    stub.upsert_ticket_record = AsyncMock()
    # The same stub stands in for the graph stub too; the ticket and the note are in the graph.
    graph = GraphServer(existing=("proj::ticket/github/101", "proj::knowledge/note/abc"))
    stub.batch_upsert = AsyncMock(side_effect=graph.batch_upsert)
    _patch_state_stub(monkeypatch, stub)

    await advance_ticket_distill(
        "bind-1", "101", "fp-101", "Fix login", 1700, "proj::ticket/github/101",
        "proj::knowledge/note/abc",
    )

    rec = stub.upsert_ticket_record.call_args.args[0].record
    assert rec.distill_status == "distilled"
    assert rec.fingerprint == "fp-101"          # watermark preserved
    assert rec.graph_fqn == "proj::ticket/github/101"
    assert rec.subject == "Fix login"
    assert rec.knowledge_fqn == "proj::knowledge/note/abc"
    assert rec.updated_on.seconds == 1700
    assert rec.last_distilled_at.seconds > 0    # stamped now

    # Graph node stamped distilled in place — a stamp, which never creates the ticket.
    [node], [edge] = _sent(stub)
    assert node.fqn == "proj::ticket/github/101"
    assert node.label == "Ticket"
    assert node.existing_only
    assert node.properties["distill_state"] == "distilled"
    assert node.properties["knowledge_fqn"] == "proj::knowledge/note/abc"
    # And the distilled note is linked back to the ticket.
    assert edge.edge_type == "DISTILLED_FROM"
    assert edge.source_fqn == "proj::knowledge/note/abc"  # KnowledgeEntry
    assert edge.target_fqn == "proj::ticket/github/101"  # Ticket


@pytest.mark.asyncio
async def test_record_distill_run_journals_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_stub = MagicMock()
    state_stub.record_ticket_ingest_run = AsyncMock()
    _patch_state_stub(monkeypatch, state_stub)

    await record_ticket_distill_run("bind-1", "101", "Fix login", "distilled", 3, "")

    run = state_stub.record_ticket_ingest_run.call_args.args[0].run
    assert run.external_id == "101"
    assert run.status == "distilled"
    assert run.entries_written == 3


def test_next_cursor_barrier_logic() -> None:
    # No failures → max seen.
    assert _next_cursor("", [100, 300, 200], []) == datetime.fromtimestamp(
        300, tz=UTC,
    ).isoformat()
    # A failure pins the cursor below the earliest failure.
    assert _next_cursor("", [100, 200, 300, 400], [300]) == datetime.fromtimestamp(
        200, tz=UTC,
    ).isoformat()
    # The earliest failure precedes everything successful → do not advance.
    assert _next_cursor("", [200, 300], [100]) is None
    # Nothing seen → do not advance.
    assert _next_cursor("", [], []) is None
    # Candidate equals the current cursor → no redundant write.
    current = datetime.fromtimestamp(300, tz=UTC).isoformat()
    assert _next_cursor(current, [100, 300], []) is None


# --------------------------------------------------------------------------- #
# The advisory tail must not be able to lose the sync (production 2026-09-10)  #
# --------------------------------------------------------------------------- #
#
# Measured on the live install, one Redmine source, over six hours:
#
#     1200 detail fetches   50 DISTINCT ids, each fetched 24 times
#     sync_cursor           frozen at 2026-09-10T09:44:08Z for five days
#     per attempt           list 20:15:05 -> 50 details by 20:15:07 -> mentions
#                           reconciled 20:15:17 -> graph request CANCELLED 20:25:05
#
# So the work took twelve seconds and the activity then sat for 588 more inside
# `GetTicketCodeLinks(diagnose=True)` until Temporal's 600 s `start_to_close_timeout`
# cancelled it. The diagnosis counts entity matches per pattern, and a pattern with no
# required literal costs a full label scan — 27.11 s for ONE, measured on this corpus
# (`knowledge/decision/a9e00c1efc4d4a769bce948dc65a9078`) — with one count per distinct
# pattern, so it is unbounded by construction.
#
# The cursor write sat AFTER that read. An advisory question nobody waits for therefore
# took the whole sync down with it, and because the cursor never moved the next sweep
# re-did the same 50 tickets. Ticket sync was dead for five days while every unit test
# passed.
#
# Cancellation is the discriminating input in the first test: it is exactly what Temporal
# does at the deadline, and on the pre-fix order the cursor has not been written when it
# arrives.


def _hanging_diagnosis() -> tuple[AsyncMock, asyncio.Event]:
    """A `get_ticket_code_links` that never answers, and the latch that frees it."""
    released = asyncio.Event()

    async def never_returns(_request: object) -> object:
        await released.wait()
        return SimpleNamespace(json_payload="{}")

    return AsyncMock(side_effect=never_returns), released


def _one_new_ticket(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, MagicMock]:
    """One brand-new ticket to sync — enough for the cursor to have somewhere to go."""
    get_ticket = AsyncMock(
        return_value=MagicMock(found=True, ticket=_full_ticket("1", "fp-1", 100)),
    )
    _ticket, state_stub, graph_stub = _install(
        monkeypatch,
        summaries=[_summary("1", "rev:100", 100)],
        stored=[],
        get_ticket=get_ticket,
    )
    return state_stub, graph_stub


@pytest.mark.asyncio
async def test_the_cursor_is_committed_before_the_advisory_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancellation inside the diagnosis must not cost the sweep its cursor."""
    state_stub, graph_stub = _one_new_ticket(monkeypatch)
    graph_stub.get_ticket_code_links, released = _hanging_diagnosis()

    task = asyncio.create_task(sync_ticket_source(_SOURCE))
    try:
        for _ in range(300):
            if state_stub.update_ticket_source_cursor.await_count:
                break
            await asyncio.sleep(0.01)
        task.cancel()
    finally:
        released.set()
    with contextlib.suppress(asyncio.CancelledError, TimeoutError):
        await task

    state_stub.update_ticket_source_cursor.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_diagnosis_that_never_answers_costs_only_its_own_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bounded, so the activity REACHES its end and the status stays honest.

    `_check_code_resolution` already models "could not ask" as `None`, and `None` means the
    caller must leave the status alone rather than stamp a warning it failed to re-derive.
    The call simply had no bound, so instead of returning `None` it hung.
    """
    state_stub, graph_stub = _one_new_ticket(monkeypatch)
    graph_stub.get_ticket_code_links, released = _hanging_diagnosis()
    monkeypatch.setattr(mod, "_ADVISORY_TAIL_TIMEOUT_SECONDS", 0.2)

    try:
        result = await asyncio.wait_for(sync_ticket_source(_SOURCE), timeout=20)
    finally:
        released.set()

    assert result.ok is True
    assert result.status == "OK"
    assert result.tickets_written == 1
    state_stub.update_ticket_source_cursor.assert_awaited_once()
    # …and the status a person reads must NOT be a bare OK: the sync worked, the verdict was
    # never asked, and a clean bill would claim both.
    written = state_stub.set_project_ticket_source_poll_status.await_args
    assert written is not None, "the sweep never wrote a poll status"
    request = written.args[0] if written.args else written.kwargs["request"]
    assert "not re-derived" in request.error, request.error


@pytest.mark.asyncio
async def test_the_budget_covers_the_whole_tail_not_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the shape of the fix: a hang in a NEIGHBOURING advisory step.

    One budget over the tail rather than one per call, so an advisory step added later
    inherits the bound instead of needing its author to remember it. `reconcile_ticket_mentions`
    is the neighbour: it ran in twelve seconds on production and is just as unbounded.
    """
    state_stub, graph_stub = _one_new_ticket(monkeypatch)
    released = asyncio.Event()

    async def never_returns(_request: object) -> object:
        await released.wait()
        return SimpleNamespace()

    graph_stub.reconcile_ticket_mentions = AsyncMock(side_effect=never_returns)
    monkeypatch.setattr(mod, "_ADVISORY_TAIL_TIMEOUT_SECONDS", 0.2)

    try:
        result = await asyncio.wait_for(sync_ticket_source(_SOURCE), timeout=20)
    finally:
        released.set()

    assert result.tickets_written == 1
    state_stub.update_ticket_source_cursor.assert_awaited_once()
