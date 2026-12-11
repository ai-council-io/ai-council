"""A ticket sweep does bounded work whatever the source holds (ADR-173, ADR-174).

keycloak/keycloak held 20 545 issues on 2026-09-28 (``tests/scale_profile.py``); the largest
Redmine source before it held 116. The sweep was written for the second: it listed a source
from its cursor with no bound, read EVERY record of the source to diff against, handed every
changed ticket to distillation in one Temporal payload, and re-asserted every distilled
record into the graph — on every sweep, every fifteen minutes. Here the sweep runs at TEN
TIMES keycloak and must do the same work it does for one ticket's worth of change: a bounded
listing, record reads by slice, a bounded distillation hand-off.

The three gRPC boundaries are fakes. The ticketing fake reads its listing through the REAL
``ticketing_service.listing.read_listing`` — the rule the adapters apply — so the bound the
sweep asks for is the bound it gets; the state fake answers the slice questions the way
``StateRepository`` does on PostgreSQL (``tests/integration/
test_a_ticket_source_is_read_by_slices_postgres.py``).
"""
from __future__ import annotations

import time
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import ListTicketRecordsRequest, TicketRecord
from ai_council_proto.ai_council.ticketing.v1 import (
    ListChangedTicketsResponse,
    Ticket,
    TicketSummary,
)
from ai_council_shared.graph_batch import decode_rows
from orchestrator_service.activities import ticket_source_poll as mod
from orchestrator_service.activities.ticket_source_poll import (
    TicketSourceToPoll,
    list_ticket_sources_for_poll,
    sync_ticket_source,
)
from temporalio.converter import DataConverter
from ticketing_service.adapter import TicketSummary as AdapterSummary
from ticketing_service.listing import ListedItem, ListingShape, read_listing

from tests.graph_batch_doubles import GraphServer
from tests.scale_profile import HEADROOM, KEYCLOAK_ISSUES, TEMPORAL_BLOB_LIMIT

_T0 = 1_780_000_000
_SOURCE = TicketSourceToPoll(
    source_id="bind-gh",
    project_id="proj-kc",
    owner_id="owner-1",
    provider="github",
    base_url="https://api.github.com",
    project_identifier="keycloak/keycloak",
)


# ---------------------------------------------------------------------------
# the three boundaries
# ---------------------------------------------------------------------------


@dataclass
class _Tracker:
    """A source of ``count`` tickets, one per second from ``_T0``; ``pull_requests`` extra
    entries interleaved in the listing, each a second after the ticket before it."""

    count: int
    pull_requests: int = 0
    #: The reading ticketing-service reads with (ADR-173). A reading above 0 reads a body the
    #: first one did not — its fingerprint differs.
    reading: int = 0
    listed: list[Any] = field(default_factory=list)
    fetched: list[Any] = field(default_factory=list)

    def _entries(self) -> list[tuple[int, str, bool]]:
        out = [(_T0 + n * 2, str(n), True) for n in range(self.count)]
        out += [(_T0 + n * 2 + 1, f"pr{n}", False) for n in range(self.pull_requests)]
        return sorted(out)

    async def list_changed_tickets(self, req: Any) -> ListChangedTicketsResponse:  # noqa: ANN401
        self.listed.append(req)
        entries = self._entries()
        times = [entry[0] for entry in entries]
        since = datetime.fromtimestamp(req.since.seconds, UTC) if req.since.seconds else None

        async def read_page(window: datetime | None, page: int) -> list[ListedItem]:
            start = bisect_left(times, int(window.timestamp())) if window is not None else 0
            chosen = entries[start + (page - 1) * 100: start + page * 100]
            return [
                ListedItem(
                    key=key,
                    updated_on=datetime.fromtimestamp(at, UTC),
                    summary=AdapterSummary(
                        external_id=key, subject=f"Issue {key}", status="Open",
                        tracker="Issue", fingerprint=f"rev:{at}",
                        updated_on=datetime.fromtimestamp(at, UTC), web_url="",
                    ) if is_ticket else None,
                )
                for at, key, is_ticket in chosen
            ]

        listing = await read_listing(
            read_page, since=since, limit=req.limit,
            shape=ListingShape(page_size=100, max_pages=10_000),
        )
        resp = ListChangedTicketsResponse(tickets=[
            TicketSummary(
                external_id=s.external_id, subject=s.subject, status=s.status,
                fingerprint=s.fingerprint,
                updated_on=Timestamp(seconds=int(s.updated_on.timestamp())),
            )
            for s in listing.tickets
        ], reading_version=self.reading)
        if listing.scanned_through is not None:
            resp.scanned_through = Timestamp(seconds=int(listing.scanned_through.timestamp()))
        return resp

    async def get_ticket(self, req: Any) -> Any:  # noqa: ANN401
        self.fetched.append(req)
        n = int(req.external_id)
        ticket = Ticket(
            external_id=req.external_id, subject=f"Issue {n}", status="Open",
            status_id=1, tracker_lifecycle="open",
            fingerprint=f"body-{n}" if not self.reading else f"body-{n}-read-{self.reading}",
            updated_on=Timestamp(seconds=_T0 + n * 2), reading_version=self.reading,
        )
        return MagicMock(found=True, ticket=ticket)


@dataclass
class _State:
    """state-service's ticket records, answering slices as ``StateRepository`` does."""

    records: dict[str, TicketRecord] = field(default_factory=dict)
    reads: list[ListTicketRecordsRequest] = field(default_factory=list)
    cursor: str = ""

    async def list_ticket_records(self, req: ListTicketRecordsRequest) -> Any:  # noqa: ANN401
        self.reads.append(req)
        rows = list(self.records.values())
        if req.external_ids:
            wanted = set(req.external_ids)
            rows = [r for r in rows if r.external_id in wanted]
        if req.distill_status:
            rows = [r for r in rows if r.distill_status == req.distill_status]
        if req.distilled_since.seconds:
            rows = [r for r in rows if r.last_distilled_at.seconds >= req.distilled_since.seconds]
        if req.read_before_version:
            rows = [
                r for r in rows
                if r.reading_version < req.read_before_version and r.distill_status != "stale"
            ]
        rows.sort(key=lambda r: (r.updated_on.seconds, r.external_id))
        if req.limit > 0:
            rows = rows[:req.limit]
        return MagicMock(records=rows)

    async def list_shared_distill_notes(self, _req: Any) -> Any:  # noqa: ANN401
        distilled = [
            r for r in self.records.values()
            if r.distill_status == "distilled" and r.knowledge_fqn
        ]
        owners: dict[str, int] = {}
        for r in distilled:
            owners[r.knowledge_fqn] = owners.get(r.knowledge_fqn, 0) + 1
        shared = [r for r in distilled if owners[r.knowledge_fqn] > 1]
        return MagicMock(records=sorted(shared, key=lambda r: (r.knowledge_fqn, r.external_id)))

    async def upsert_ticket_record(self, req: Any) -> None:  # noqa: ANN401
        self.records[req.record.external_id] = req.record

    async def update_ticket_source_cursor(self, req: Any) -> None:  # noqa: ANN401
        self.cursor = req.cursor

    async def mark_ticket_records_stale(self, _req: Any) -> Any:  # noqa: ANN401
        return MagicMock(marked=0)

    async def record_ticket_ingest_run(self, _req: Any) -> None:  # noqa: ANN401
        return None

    async def set_project_ticket_source_poll_status(self, _req: Any) -> None:  # noqa: ANN401
        return None


def _install(
    monkeypatch: pytest.MonkeyPatch, tracker: _Tracker, state: _State,
) -> MagicMock:
    graph = MagicMock()
    # Answers as graph-service does: the sweep reads what each write says it wrote.
    graph.batch_upsert = AsyncMock(side_effect=GraphServer().batch_upsert)
    graph.reconcile_ticket_mentions = AsyncMock()
    graph.get_ticket_code_links = AsyncMock(return_value=MagicMock(json_payload="{}"))

    def fake_create_stub(stub_cls, _host, **_kw: object):  # noqa: ANN001, ANN202
        name = stub_cls.__name__
        if "Ticketing" in name:
            return tracker, MagicMock()
        if "Graph" in name:
            return graph, MagicMock()
        return state, MagicMock()

    monkeypatch.setattr(mod, "create_stub", fake_create_stub)
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())
    return graph


def _distilled_record(n: int, *, distilled_at: int) -> TicketRecord:
    return TicketRecord(
        source_id=_SOURCE.source_id, external_id=str(n), fingerprint=f"body-{n}",
        subject=f"Issue {n}", distill_status="distilled", knowledge_fqn=f"k/{n}",
        graph_fqn=f"proj-kc::ticket/github/{n}",
        updated_on=Timestamp(seconds=_T0 + n * 2),
        last_distilled_at=Timestamp(seconds=distilled_at),
    )


def _payload_bytes(value: object) -> int:
    """What Temporal would carry for ``value`` as an activity result."""
    (payload,) = DataConverter.default.payload_converter.to_payloads([value])
    return len(payload.data)


# ---------------------------------------------------------------------------
# at ten times the largest source
# ---------------------------------------------------------------------------


_TEN_TIMES = KEYCLOAK_ISSUES.tickets * HEADROOM


@pytest.mark.asyncio
async def test_a_first_sweep_of_ten_times_keycloak_does_one_sweeps_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = _Tracker(count=_TEN_TIMES)
    state = _State()
    _install(monkeypatch, tracker, state)

    result = await sync_ticket_source(_SOURCE)

    (listing,) = tracker.listed
    assert listing.limit == mod._MAX_TICKETS_PER_SWEEP
    assert len(tracker.fetched) <= mod._MAX_TICKETS_PER_SWEEP
    assert result.tickets_written == len(tracker.fetched)
    # What goes to distillation is bounded, and so is what crosses Temporal.
    assert len(result.distillable) <= mod._MAX_DISTILL_PER_SWEEP
    assert _payload_bytes(result) < TEMPORAL_BLOB_LIMIT // 64
    # Every record read is a slice, never the source.
    for read in state.reads:
        assert read.external_ids or read.distill_status or read.read_before_version, read
        assert read.external_ids or read.limit or read.distilled_since.seconds, read
    assert state.cursor == datetime.fromtimestamp(
        _T0 + (len(tracker.fetched) - 1) * 2, UTC,
    ).isoformat()


@pytest.mark.asyncio
async def test_successive_sweeps_walk_the_source_and_never_step_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = _Tracker(count=_TEN_TIMES)
    state = _State()
    _install(monkeypatch, tracker, state)
    source = _SOURCE
    cursors: list[str] = []
    for _ in range(5):
        before = len(tracker.fetched)
        await sync_ticket_source(source)
        assert len(tracker.fetched) - before <= mod._MAX_TICKETS_PER_SWEEP + 1
        cursors.append(state.cursor)
        source = replace(source, sync_cursor=state.cursor)
    assert cursors == sorted(cursors)
    assert len(set(cursors)) == len(cursors), "every sweep moved the cursor"
    # Five sweeps imported five sweeps' worth — each ticket once, none skipped.
    assert set(state.records) == {str(n) for n in range(len(state.records))}


@pytest.mark.asyncio
async def test_the_graph_reconcile_is_a_window_not_the_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ten times keycloak already distilled — the steady state of a whole-history import —
    and three of them distilled in the last hour. The reconcile re-asserts those three."""
    now = int(time.time())
    state = _State(records={
        str(n): _distilled_record(n, distilled_at=now - 10 * 86_400) for n in range(_TEN_TIMES)
    })
    for n in (5, 6, 7):
        state.records[str(n)] = _distilled_record(n, distilled_at=now - 3600)
    tracker = _Tracker(count=0)
    graph = _install(monkeypatch, tracker, state)

    await sync_ticket_source(_SOURCE)

    reconciled = [
        node.fqn for call in graph.batch_upsert.await_args_list
        for node in decode_rows(call.args[0].rows)[0]
    ]
    assert sorted(reconciled) == [f"proj-kc::ticket/github/{n}" for n in (5, 6, 7)]


@pytest.mark.asyncio
async def test_a_note_two_tickets_share_is_unhooked_before_the_reconcile_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AF-147 end to end: the reconcile reads its window AFTER the re-arm wrote, so it finds
    the pair pending and does not re-assert the edge the re-arm just undid."""
    now = int(time.time())
    state = _State(records={
        str(n): replace(_distilled_record(n, distilled_at=now - 60), knowledge_fqn="k/shared")
        for n in (1, 2)
    })
    state.records["3"] = _distilled_record(3, distilled_at=now - 60)
    graph = _install(monkeypatch, _Tracker(count=0), state)

    await sync_ticket_source(_SOURCE)

    assert {n: (r.distill_status, r.knowledge_fqn) for n, r in state.records.items()} == {
        "1": ("pending", ""), "2": ("pending", ""), "3": ("distilled", "k/3"),
    }
    edges = [
        (edge.source_fqn, edge.target_fqn)
        for call in graph.batch_upsert.await_args_list
        for edge in decode_rows(call.args[0].rows)[1]
    ]
    assert edges == [("k/3", "proj-kc::ticket/github/3")]


@pytest.mark.asyncio
async def test_a_backlog_of_pending_tickets_drains_oldest_first_in_bounded_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ten times keycloak written and waiting (an import the host worker has not caught up
    with). A sweep with nothing new re-arms a bounded slice of the oldest."""
    state = _State(records={
        str(n): TicketRecord(
            source_id=_SOURCE.source_id, external_id=str(n), fingerprint=f"body-{n}",
            subject=f"Issue {n}", distill_status="pending",
            graph_fqn=f"proj-kc::ticket/github/{n}", updated_on=Timestamp(seconds=_T0 + n * 2),
        )
        for n in range(_TEN_TIMES)
    })
    tracker = _Tracker(count=_TEN_TIMES)
    _install(monkeypatch, tracker, state)
    source = replace(
        _SOURCE, sync_cursor=datetime.fromtimestamp(_T0 + _TEN_TIMES * 2, UTC).isoformat(),
    )

    result = await sync_ticket_source(source)

    assert [i.external_id for i in result.distillable] == [
        str(n) for n in range(mod._MAX_DISTILL_PER_SWEEP)
    ]
    assert len(tracker.fetched) == mod._MAX_DISTILL_PER_SWEEP
    for read in state.reads:
        assert read.external_ids or read.limit or read.distilled_since.seconds, read


@pytest.mark.asyncio
async def test_ten_times_keycloak_synced_by_an_older_reading_is_read_again_in_bounded_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-173. A reading that sees more (GitHub 1: what closed an issue) meets a source ten
    times keycloak, every record written by the reading before it and distilled long ago —
    a whole-history import, the day the new reading ships. The listing brings nothing new.
    One sweep reads again one bounded slice, the oldest, and hands a bounded share to
    distillation; the rest waits for the sweeps after, and nothing reads the source whole."""
    state = _State(records={
        str(n): _distilled_record(n, distilled_at=1_780_000_000) for n in range(_TEN_TIMES)
    })
    tracker = _Tracker(count=_TEN_TIMES, reading=1)
    _install(monkeypatch, tracker, state)
    source = replace(
        _SOURCE, sync_cursor=datetime.fromtimestamp(_T0 + _TEN_TIMES * 2, UTC).isoformat(),
    )

    result = await sync_ticket_source(source)

    assert [req.external_id for req in tracker.fetched] == [
        str(n) for n in range(mod._MAX_REREAD_PER_SWEEP)
    ]
    assert result.tickets_reread == mod._MAX_REREAD_PER_SWEEP
    assert len(result.distillable) <= mod._MAX_DISTILL_PER_SWEEP
    assert _payload_bytes(result) < TEMPORAL_BLOB_LIMIT // 64
    for read in state.reads:
        assert read.external_ids or read.limit or read.distilled_since.seconds, read
    (reread,) = [r for r in state.reads if r.read_before_version]
    assert (reread.read_before_version, reread.limit) == (1, mod._MAX_REREAD_PER_SWEEP)
    read_again = [state.records[str(n)] for n in range(mod._MAX_REREAD_PER_SWEEP)]
    assert {(r.reading_version, r.distill_status) for r in read_again} == {(1, "pending")}
    assert state.records[str(mod._MAX_REREAD_PER_SWEEP)].reading_version == 0


# ---------------------------------------------------------------------------
# the rules, one input each
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_listing_starts_at_the_horizon_when_it_is_later_than_the_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = _Tracker(count=0)
    _install(monkeypatch, tracker, _State())
    horizon = _T0 + 5000
    source = replace(
        _SOURCE,
        sync_cursor=datetime.fromtimestamp(_T0 + 100, UTC).isoformat(),
        import_since_seconds=horizon,
    )
    await sync_ticket_source(source)
    assert tracker.listed[0].since.seconds == horizon


@pytest.mark.asyncio
async def test_the_cursor_wins_over_an_earlier_horizon(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _Tracker(count=0)
    _install(monkeypatch, tracker, _State())
    source = replace(
        _SOURCE,
        sync_cursor=datetime.fromtimestamp(_T0 + 9000, UTC).isoformat(),
        import_since_seconds=_T0,
    )
    await sync_ticket_source(source)
    assert tracker.listed[0].since.seconds == _T0 + 9000


@pytest.mark.asyncio
async def test_a_run_of_pull_requests_moves_the_cursor_past_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every listed entry is a pull request: no ticket, and still progress — the cursor
    built from tickets alone would stay and re-read this run forever."""
    tracker = _Tracker(count=0, pull_requests=50)
    state = _State()
    _install(monkeypatch, tracker, state)

    result = await sync_ticket_source(_SOURCE)

    assert result.tickets_seen == 0
    assert state.cursor == datetime.fromtimestamp(_T0 + 49 * 2 + 1, UTC).isoformat()


@pytest.mark.asyncio
async def test_a_loop_that_ran_out_of_time_does_not_claim_the_rest_of_the_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = _Tracker(count=10, pull_requests=10)
    state = _State()
    _install(monkeypatch, tracker, state)
    clock = iter([0.0, 0.0, 1.0, 2.0] + [10_000.0] * 100)
    # The module's own name for the clock — never `time.monotonic` itself, which the event
    # loop reads too.
    monkeypatch.setattr(mod, "monotonic", lambda: next(clock))

    result = await sync_ticket_source(_SOURCE)

    assert result.tickets_seen == 3
    # The cursor stops at the last ticket processed (#2), not at how far the listing read.
    assert state.cursor == datetime.fromtimestamp(_T0 + 2 * 2, UTC).isoformat()


@pytest.mark.asyncio
async def test_the_tracker_saying_rejected_reaches_the_distillation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = _Tracker(count=1)

    async def rejected(req: Any) -> Any:  # noqa: ANN401
        tracker.fetched.append(req)
        return MagicMock(found=True, ticket=Ticket(
            external_id="0", subject="Issue 0", status="Closed as not planned", status_id=3,
            status_is_closed=True, tracker_lifecycle="rejected", fingerprint="body-0",
            updated_on=Timestamp(seconds=_T0),
        ))

    tracker.get_ticket = rejected  # type: ignore[method-assign]
    _install(monkeypatch, tracker, _State())

    result = await sync_ticket_source(_SOURCE)

    (item,) = result.distillable
    assert (item.lifecycle, item.lifecycle_decided_by) == ("rejected", "tracker_reason")
    # A GitHub number means nothing without its repository — every fetch names it.
    assert {req.project_identifier for req in tracker.fetched} == {"keycloak/keycloak"}


@pytest.mark.asyncio
async def test_the_poll_carries_each_bindings_horizon(monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_council_proto.ai_council.state.v1 import ProjectTicketSource

    with_horizon = ProjectTicketSource(
        id="a", project_id="p", provider="github", owner_id="o",
        import_since=Timestamp(seconds=_T0),
    )
    whole = ProjectTicketSource(id="b", project_id="p", provider="redmine", owner_id="o")
    stub = MagicMock()
    stub.list_ticket_sources_for_poll = AsyncMock(
        return_value=MagicMock(sources=[with_horizon, whole]),
    )
    monkeypatch.setattr(mod, "create_stub", lambda *_a, **_k: (stub, MagicMock()))
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())

    polled = await list_ticket_sources_for_poll()

    assert [(s.source_id, s.import_since_seconds) for s in polled] == [("a", _T0), ("b", 0)]
