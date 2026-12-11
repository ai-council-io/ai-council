"""A reading that sees more of a tracker reaches the tickets synced before it (ADR-173).

The sweep reads a ticket when its ``updated_on`` moves (ADR-056, tier 1). The five closed
keycloak issues of impediment 385656f0 never change again, so a reading that starts to see
what closed them — GitHub's closing events — would never reach them, and a distillation that
already asked for exactly that would keep its gap for good. So ticketing-service names the
reading (``reading_version``), every record keeps the one that wrote it, and the sweep:

* treats a listed ticket an older reading wrote as changed (tier 1 is about the TRACKER
  moving; a reader that learned to read more is movement too);
* reads again, a bounded slice per sweep, the records an older reading wrote that the listing
  did not bring;
* re-arms a pending ticket only onto a graph node that holds what the re-arm read.

The three gRPC boundaries are fakes; the state fake answers ``read_before_version`` the way
``StateRepository`` does on PostgreSQL
(``tests/integration/test_a_ticket_source_is_read_by_slices_postgres.py``).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.graph.v1 import BatchUpsertResponse
from ai_council_proto.ai_council.state.v1 import TicketRecord
from ai_council_proto.ai_council.ticketing.v1 import (
    ListChangedTicketsResponse,
    Ticket,
    TicketJournalEntry,
    TicketSummary,
)
from ai_council_shared.graph_batch import decode_rows
from grpclib import GRPCError
from grpclib.const import Status
from orchestrator_service.activities import ticket_source_poll as mod
from orchestrator_service.activities.ticket_source_poll import (
    TicketSourceToPoll,
    advance_ticket_distill,
    sync_ticket_source,
)

_SOURCE = TicketSourceToPoll(
    source_id="bind-gh", project_id="proj-kc", owner_id="owner-1", provider="github",
    base_url="https://api.github.com", project_identifier="keycloak/keycloak",
    # Past everything below: the listing brings nothing unless a test lists something.
    sync_cursor="2026-09-28T00:00:00+00:00",
)
_NOW_READING = 1
_CLOSING = TicketJournalEntry(
    author="ahus1", notes="Closed by pull request #52077 (merged 2026-08-27): Stabilize",
    changes=["status: Open -> Closed"], created_on=Timestamp(seconds=1_787_000_000),
)


def _ticket(external_id: str, *, closing: bool = True, updated: int = 1_788_000_000) -> Ticket:
    """What the CURRENT reading returns: the closing entry is what it adds."""
    return Ticket(
        external_id=external_id, subject=f"Issue {external_id}", status="Closed", status_id=2,
        status_is_closed=True, tracker_lifecycle="done",
        journals=[_CLOSING] if closing else [],
        fingerprint=f"read-by-1-{external_id}" if closing else f"read-by-0-{external_id}",
        updated_on=Timestamp(seconds=updated), reading_version=_NOW_READING,
    )


def _record(external_id: str, *, reading: int = 0, status: str = "distilled",
            fingerprint: str | None = None, updated: int = 1_788_000_000) -> TicketRecord:
    record = TicketRecord(
        source_id=_SOURCE.source_id, external_id=external_id,
        fingerprint=fingerprint or f"read-by-0-{external_id}", subject=f"Issue {external_id}",
        distill_status=status, knowledge_fqn=f"k/{external_id}" if status == "distilled" else "",
        graph_fqn=f"proj-kc::ticket/github/{external_id}",
        updated_on=Timestamp(seconds=updated), reading_version=reading,
    )
    if status == "distilled":
        record.last_distilled_at = Timestamp(seconds=1_788_100_000)
    return record


@dataclass
class _World:
    records: dict[str, TicketRecord] = field(default_factory=dict)
    listed: list[TicketSummary] = field(default_factory=list)
    tickets: dict[str, Ticket] = field(default_factory=dict)
    fail: set[str] = field(default_factory=set)
    fetched: list[str] = field(default_factory=list)
    reads: list[Any] = field(default_factory=list)
    statuses: list[Any] = field(default_factory=list)
    graph_nodes: list[str] = field(default_factory=list)
    cursor: str = ""

    # --- ticketing-service -----------------------------------------------------------
    async def list_changed_tickets(self, _req: Any) -> ListChangedTicketsResponse:  # noqa: ANN401
        return ListChangedTicketsResponse(tickets=self.listed, reading_version=_NOW_READING)

    async def get_ticket(self, req: Any) -> Any:  # noqa: ANN401
        self.fetched.append(req.external_id)
        if req.external_id in self.fail:
            raise GRPCError(Status.UNAVAILABLE, f"GitHub could not answer for #{req.external_id} now")
        ticket = self.tickets.get(req.external_id)
        return MagicMock(found=ticket is not None, ticket=ticket)

    # --- state-service ---------------------------------------------------------------
    async def list_ticket_records(self, req: Any) -> Any:  # noqa: ANN401
        self.reads.append(req)
        rows = list(self.records.values())
        if req.external_ids:
            rows = [r for r in rows if r.external_id in set(req.external_ids)]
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
        return MagicMock(records=rows[:req.limit] if req.limit else rows)

    async def list_shared_distill_notes(self, _req: Any) -> Any:  # noqa: ANN401
        return MagicMock(records=[])

    async def upsert_ticket_record(self, req: Any) -> None:  # noqa: ANN401
        self.records[req.record.external_id] = req.record

    async def update_ticket_source_cursor(self, req: Any) -> None:  # noqa: ANN401
        self.cursor = req.cursor

    async def mark_ticket_records_stale(self, req: Any) -> Any:  # noqa: ANN401
        for external_id in req.external_ids:
            self.records[external_id].distill_status = "stale"
        return MagicMock(marked=len(req.external_ids))

    async def record_ticket_ingest_run(self, _req: Any) -> None:  # noqa: ANN401
        return None

    async def set_project_ticket_source_poll_status(self, req: Any) -> None:  # noqa: ANN401
        self.statuses.append(req)


def _install(monkeypatch: pytest.MonkeyPatch, world: _World) -> MagicMock:
    graph = MagicMock()

    async def batch_upsert(req: Any) -> BatchUpsertResponse:  # noqa: ANN401
        nodes, edges = decode_rows(req.rows)
        world.graph_nodes.extend(n.fqn for n in nodes if "journals" in n.properties)
        return BatchUpsertResponse(upserted_nodes=len(nodes), created_edges=len(edges))

    graph.batch_upsert = AsyncMock(side_effect=batch_upsert)
    graph.reconcile_ticket_mentions = AsyncMock()
    graph.get_ticket_code_links = AsyncMock(
        return_value=MagicMock(json_payload=json.dumps({"diagnosis": {}})),
    )

    def fake_create_stub(stub_cls, _host, **_kw: object):  # noqa: ANN001, ANN202
        if "Graph" in stub_cls.__name__:
            return graph, MagicMock()
        return world, MagicMock()

    monkeypatch.setattr(mod, "create_stub", fake_create_stub)
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())
    return graph


# ---------------------------------------------------------------------------
# tier 1: an older reading is not "unchanged"
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_listed_ticket_an_older_reading_wrote_is_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(
        records={"52868": _record("52868"), "52074": _record("52074", reading=_NOW_READING,
                                                              fingerprint="read-by-1-52074")},
        listed=[
            TicketSummary(external_id="52868", subject="Issue 52868",
                          updated_on=Timestamp(seconds=1_788_000_000)),
            # The control: the same updated_on, read by the current reading — skipped.
            TicketSummary(external_id="52074", subject="Issue 52074",
                          updated_on=Timestamp(seconds=1_788_000_000)),
        ],
        tickets={"52868": _ticket("52868"), "52074": _ticket("52074")},
    )
    _install(monkeypatch, world)

    result = await sync_ticket_source(_SOURCE)

    assert world.fetched == ["52868"]
    assert result.tickets_skipped == 1
    rewritten = world.records["52868"]
    assert (rewritten.fingerprint, rewritten.reading_version, rewritten.distill_status) == (
        "read-by-1-52868", _NOW_READING, "pending",
    )
    assert [i.external_id for i in result.distillable] == ["52868"]
    assert world.graph_nodes == ["proj-kc::ticket/github/52868"]


@pytest.mark.asyncio
async def test_a_reread_that_changes_nothing_keeps_the_distillation_and_records_the_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An open issue nothing closed or referenced: the new reading says what the old one said.
    world = _World(
        records={"7": _record("7", fingerprint="read-by-0-7")},
        tickets={"7": _ticket("7", closing=False)},
    )
    _install(monkeypatch, world)

    result = await sync_ticket_source(_SOURCE)

    kept = world.records["7"]
    assert (kept.reading_version, kept.distill_status, kept.knowledge_fqn) == (
        _NOW_READING, "distilled", "k/7",
    )
    assert kept.last_distilled_at.seconds == 1_788_100_000
    assert result.distillable == []
    # The body WAS read, so its node is written from it — a record is no proof the node exists
    # (2026-09-30: 816 records whose node a skewed graph-service never wrote). Distillation is
    # kept: that is the fingerprint's question, and the body reads the same.
    assert world.graph_nodes == ["proj-kc::ticket/github/7"]


# ---------------------------------------------------------------------------
# the re-read slice
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_records_an_older_reading_wrote_are_read_again_oldest_first_in_bounded_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count = mod._MAX_REREAD_PER_SWEEP + 7
    world = _World(
        records={
            str(n): _record(str(n), updated=1_780_000_000 + n) for n in range(count)
        },
        tickets={str(n): _ticket(str(n)) for n in range(count)},
    )
    world.records["gone"] = _record("gone", status="stale", updated=1_700_000_000)
    world.records["current"] = _record(
        "current", reading=_NOW_READING, fingerprint="read-by-1-current", updated=1_700_000_000,
    )
    _install(monkeypatch, world)

    result = await sync_ticket_source(_SOURCE)

    assert world.fetched == [str(n) for n in range(mod._MAX_REREAD_PER_SWEEP)]
    assert result.tickets_reread == mod._MAX_REREAD_PER_SWEEP
    # The slice was asked for, never the source.
    (reread,) = [r for r in world.reads if r.read_before_version]
    assert (reread.read_before_version, reread.limit) == (
        _NOW_READING, mod._MAX_REREAD_PER_SWEEP,
    )
    # Changed bodies go to distillation within its own bound; the rest wait as pending.
    assert len(result.distillable) == mod._MAX_DISTILL_PER_SWEEP
    assert {world.records[str(n)].distill_status for n in range(mod._MAX_REREAD_PER_SWEEP)} == {
        "pending",
    }
    assert world.records[str(count - 1)].reading_version == 0  # its turn is the next sweep

    # The next sweep takes the rest, and nothing a second time.
    second = await sync_ticket_source(_SOURCE)
    assert second.tickets_reread == count - mod._MAX_REREAD_PER_SWEEP
    assert {world.records[str(n)].reading_version for n in range(count)} == {_NOW_READING}


@pytest.mark.asyncio
async def test_a_reread_that_fails_is_named_and_waits_for_the_next_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(
        records={"52553": _record("52553"), "52557": _record("52557", updated=1_788_000_001)},
        tickets={"52553": _ticket("52553"), "52557": _ticket("52557")},
        fail={"52553"},
    )
    _install(monkeypatch, world)

    result = await sync_ticket_source(_SOURCE)

    assert result.tickets_failed == 1
    assert any("52553" in e and "could not answer" in e for e in result.errors)
    assert result.status == "PARTIAL"
    assert world.records["52553"].reading_version == 0  # read again next sweep
    assert world.records["52557"].reading_version == _NOW_READING
    # The cursor is the listing's, and a re-read never moves it.
    assert world.cursor == ""


@pytest.mark.asyncio
async def test_a_ticket_gone_from_the_tracker_is_marked_stale_not_read_forever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(records={"9": _record("9")})  # the tracker no longer has #9
    _install(monkeypatch, world)

    await sync_ticket_source(_SOURCE)
    assert world.records["9"].distill_status == "stale"

    world.fetched.clear()
    await sync_ticket_source(_SOURCE)
    assert world.fetched == []


@pytest.mark.asyncio
async def test_a_reading_the_first_one_never_rereads_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redmine reads with its first reading, 0: nothing is below it, nothing is asked."""
    world = _World(records={"1": _record("1")}, tickets={"1": _ticket("1")})
    _install(monkeypatch, world)

    async def first_reading(_req: Any) -> ListChangedTicketsResponse:  # noqa: ANN401
        return ListChangedTicketsResponse(tickets=[], reading_version=0)

    world.list_changed_tickets = first_reading  # type: ignore[method-assign]
    await sync_ticket_source(_SOURCE)
    assert world.fetched == []
    assert not [r for r in world.reads if r.read_before_version]


# ---------------------------------------------------------------------------
# the pending re-arm distils what the graph holds
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_pending_ticket_the_rearm_reads_differently_is_projected_before_it_is_distilled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The re-arm re-fetches a pending ticket and hands it to the distiller, which reads the
    GRAPH node. A node written by the older reading lacks what the re-arm just read — so the
    node is written first, or the distiller works from the old text under the new fingerprint.
    """
    world = _World(
        # Pending, and already read by the current reading — only the re-arm touches it.
        records={"1": _record("1", status="pending", reading=_NOW_READING,
                              fingerprint="stale-body")},
        tickets={"1": _ticket("1")},
    )
    _install(monkeypatch, world)

    result = await sync_ticket_source(_SOURCE)

    assert world.graph_nodes == ["proj-kc::ticket/github/1"]
    assert world.records["1"].fingerprint == "read-by-1-1"
    (item,) = result.distillable
    assert (item.external_id, item.fingerprint, item.reading_version) == (
        "1", "read-by-1-1", _NOW_READING,
    )


@pytest.mark.asyncio
async def test_a_pending_ticket_rearmed_with_the_same_body_gets_its_node_and_keeps_its_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This test used to be called "the graph already holds" — the belief that left 816 tickets
    without a node on the stand: a pending record whose node a skewed graph-service had never
    written was re-armed forever and read by the distiller as 404. The node is written from the
    re-fetched body every time; the record, whose body reads the same, is left as it is."""
    before = _record("1", status="pending", reading=_NOW_READING, fingerprint="read-by-1-1")
    world = _World(records={"1": before}, tickets={"1": _ticket("1")})
    _install(monkeypatch, world)
    result = await sync_ticket_source(_SOURCE)
    assert world.graph_nodes == ["proj-kc::ticket/github/1"]
    assert world.records["1"] is before, "a re-arm that is not a change rewrites no record"
    assert [i.external_id for i in result.distillable] == ["1"]


# ---------------------------------------------------------------------------
# every writer keeps the reading, and the poll names it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stamping_a_ticket_distilled_keeps_the_reading_that_wrote_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World()
    _install(monkeypatch, world)
    await advance_ticket_distill(
        "bind-gh", "52868", "read-by-1-52868", "Issue 52868", 1_788_000_000,
        "proj-kc::ticket/github/52868", "k/52868", _NOW_READING,
    )
    stamped = world.records["52868"]
    assert (stamped.distill_status, stamped.reading_version) == ("distilled", _NOW_READING)


@pytest.mark.asyncio
async def test_the_poll_says_which_reading_it_read_with(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World()
    _install(monkeypatch, world)
    await sync_ticket_source(_SOURCE)
    (status,) = world.statuses
    assert status.reading_version == _NOW_READING


@pytest.mark.asyncio
async def test_a_poll_that_could_not_list_names_no_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _World()
    _install(monkeypatch, world)

    async def refused(_req: Any) -> ListChangedTicketsResponse:  # noqa: ANN401
        raise GRPCError(Status.UNAVAILABLE, "GitHub answered HTTP 502")

    world.list_changed_tickets = refused  # type: ignore[method-assign]
    await sync_ticket_source(_SOURCE)
    (status,) = world.statuses
    assert status.reading_version is None


@pytest.mark.asyncio
async def test_a_listed_ticket_that_failed_is_not_asked_twice_in_one_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Listed, written by the older reading, and failing: the re-read slice holds it too, and a
    # second ask in the same sweep would only fail it twice.
    world = _World(
        records={"52553": _record("52553")},
        listed=[TicketSummary(external_id="52553", subject="Issue 52553",
                              updated_on=Timestamp(seconds=1_788_000_000))],
        fail={"52553"},
    )
    _install(monkeypatch, world)

    result = await sync_ticket_source(_SOURCE)

    assert world.fetched == ["52553"]
    assert (result.tickets_failed, result.tickets_reread) == (1, 0)
