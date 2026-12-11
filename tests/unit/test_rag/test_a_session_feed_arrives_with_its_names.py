"""The feed is composed on the SERVER: one answer carrying rows and the names they mean.

Until 2026-10-15 the join was started by the browser. The page fetched the timeline from
telemetry-service — whose rows carry hashed addresses only, because `client_hook_event` may not
hold a title (AM-2.2) — then collected the addresses and asked a second endpoint to resolve
them. The owner saw the consequence: a first frame reading `looking up the name…` on every row,
and a second frame, seconds later, with the titles.

Telemetry cannot name them (it calls neither graph-service nor rag-service, and must not), and
the gateway may not compose two sources ("No smart API gateway"), so the composition belongs
here — beside `build_access_report`, which already joins these same two services for the
most-read panel.

What these tests hold is the composition itself: the rows and their names come out of ONE call,
the project's candidate list is pulled once however many addresses the feed carries, and an
address of a project the resolver cannot read is reported as such rather than silently dropped.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import (
    GetSessionTimelineResponse,
    TimelineEntry,
    TimelineGap,
)
from ai_council_shared.telemetry.identifiers import safe_identifier

from tests.scale_profile import (
    ADDRESSES_IN_ONE_SESSION_FEED,
    HEADROOM,
    KNOWLEDGE_ENTRIES_LARGEST_BASE,
)
from tests.session_feed_doubles import GraphCandidatesDouble, TelemetryFeedDouble

PROJECT = "a1000000-0000-4000-8000-000000000001"
OTHER = "12e860e7-5b33-4bdf-969b-978719d3c8af"
SESSION = "sess-under-test"


def _delivery(*addresses: str, at: int = 1_787_000_000) -> TimelineEntry:
    """A `knowledge_delivered` row, built the way telemetry builds one."""
    return TimelineEntry(
        at=Timestamp(seconds=at),
        kind="hook_event",
        label="knowledge_delivered",
        duration_ms=0,
        success=True,
        attributes={"delivered": ",".join(addresses), "agent_id": ""},
        address_keys=["delivered"],
    )


def _feed(*entries: TimelineEntry, gaps: list[TimelineGap] | None = None):
    return GetSessionTimelineResponse(
        session_id=SESSION, entries=list(entries), gaps=list(gaps or []),
    )


async def _build(telemetry: TelemetryFeedDouble, graph: GraphCandidatesDouble):
    """Run the real composition with both services doubled at the transport."""
    from ai_council_proto.ai_council.common.v1 import TenantScope
    from rag_service import knowledge_access
    from rag_service.session_feed import build_session_feed

    knowledge_access.forget_project_candidates()

    def stub_for(cls, host, **_kwargs: object):  # noqa: ANN001, ANN202
        name = getattr(cls, "__name__", "")
        return (telemetry if "Telemetry" in name else graph), MagicMock()

    with patch("ai_council_shared.grpc_client.create_stub", side_effect=stub_for), patch(
        "ai_council_shared.grpc_client.close_channel_safely", new=AsyncMock(),
    ):
        feed = await build_session_feed(
            telemetry_host="telemetry:1",
            graph_host="graph:1",
            session_id=SESSION,
            scope=TenantScope(all_companies=True),
        )
    knowledge_access.forget_project_candidates()
    return feed


@pytest.mark.asyncio
async def test_the_rows_and_their_names_come_out_of_one_call() -> None:
    """The defect this closes: the names used to require a second request from the browser."""
    note = f"{PROJECT}::knowledge/note/realm-keys"
    rule = f"{PROJECT}::convention/knowledge-base-first"
    telemetry = TelemetryFeedDouble(
        _feed(_delivery(safe_identifier(note), safe_identifier(rule))),
    )
    graph = GraphCandidatesDouble(
        [(note, "Realm keys: how the key manager picks the signing key", "note")],
        [(rule, "Knowledge base first")],
    )

    feed = await _build(telemetry, graph)

    assert telemetry.timeline_calls == [SESSION]
    assert [entry.label for entry in feed.entries] == ["knowledge_delivered"]
    named = {item.address: item for item in feed.names}
    assert named[safe_identifier(note)].title.startswith("Realm keys")
    assert named[safe_identifier(note)].kind == "knowledge"
    # A rule is named by its own name and says which kind it is, because the feed prints that
    # beside the title and a convention is not an entry of type "".
    assert named[safe_identifier(rule)].title == "Knowledge base first"
    assert named[safe_identifier(rule)].kind == "convention"
    assert not feed.vanished
    assert not feed.unresolvable_kind


@pytest.mark.asyncio
async def test_each_project_of_the_feed_is_asked_about_separately() -> None:
    """A session's rows name entries of other projects; each is resolved against its own base.

    Measured on the stand: session `760c812d` carries addresses of four projects at once.
    Resolving one project's address against another's candidates would report it vanished —
    "this entry no longer exists" about an entry that is perfectly alive elsewhere.
    """
    here = f"{PROJECT}::knowledge/note/here"
    there = f"{OTHER}::knowledge/note/there"
    telemetry = TelemetryFeedDouble(
        _feed(_delivery(safe_identifier(here)), _delivery(safe_identifier(there), at=2)),
    )
    graph = GraphCandidatesDouble(
        [(here, "Here", "note"), (there, "There", "note")],
    )

    feed = await _build(telemetry, graph)

    assert {item.title for item in feed.names} == {"Here", "There"}
    assert not feed.vanished, "an address of the other project was called deleted"
    # Two projects, two candidate pulls — and no more.
    assert graph.list_calls == 2


@pytest.mark.asyncio
async def test_a_whole_feed_costs_one_pull_of_each_project() -> None:
    """Ten times the largest measured feed, resolved inside the process (scale_profile).

    The browser used to chunk this into 400-address requests, each of which pulled the whole
    project again: 1 881 addresses took five calls and ~20 s. In one process the matching costs
    8 ms per 400 addresses, so what must be held is the number of PULLS, which is what the
    seconds were made of.
    """
    base = KNOWLEDGE_ENTRIES_LARGEST_BASE * HEADROOM
    asked = ADDRESSES_IN_ONE_SESSION_FEED * HEADROOM
    entries = [(f"{PROJECT}::knowledge/note/entry-{n}", f"Entry {n}", "note") for n in range(base)]
    rows = [
        _delivery(safe_identifier(f"{PROJECT}::knowledge/note/entry-{n}"), at=n)
        for n in range(asked)
    ]
    telemetry = TelemetryFeedDouble(_feed(*rows))
    graph = GraphCandidatesDouble(entries)

    feed = await _build(telemetry, graph)

    assert len(feed.entries) == asked
    assert len(feed.names) == asked, "a feed of this size came back with some rows unnamed"
    assert (graph.list_calls, graph.rule_calls) == (1, 1), (
        f"{asked} addresses pulled the project {graph.list_calls} times"
    )


@pytest.mark.asyncio
async def test_an_address_the_base_no_longer_holds_is_reported_gone_not_dropped() -> None:
    """Three answers, never two: named, gone, and of a kind this resolver does not read.

    Dropping the last two would leave the reader unable to tell a deleted entry from an
    address nobody looked at — the distinction the feed's own rendering is built on.
    """
    live = f"{PROJECT}::knowledge/note/live"
    dead = safe_identifier(f"{PROJECT}::knowledge/note/deleted-long-ago")
    foreign = f"{PROJECT}::file/ui/src/App.tsx"
    telemetry = TelemetryFeedDouble(
        _feed(_delivery(safe_identifier(live), dead, foreign)),
    )
    graph = GraphCandidatesDouble([(live, "Live", "note")])

    feed = await _build(telemetry, graph)

    assert [item.title for item in feed.names] == ["Live"]
    assert feed.vanished == [dead]
    assert feed.unresolvable_kind == [foreign]


@pytest.mark.asyncio
async def test_a_feed_with_no_addresses_costs_no_pull() -> None:
    """The control. An empty feed must not pull a project's whole entry list."""
    telemetry = TelemetryFeedDouble(
        _feed(
            TimelineEntry(
                at=Timestamp(seconds=1),
                kind="tool_call",
                label="search_code",
                duration_ms=7,
                success=True,
            ),
        ),
    )
    graph = GraphCandidatesDouble([(f"{PROJECT}::knowledge/note/x", "X", "note")])

    feed = await _build(telemetry, graph)

    assert len(feed.entries) == 1
    assert not feed.names
    assert (graph.list_calls, graph.rule_calls) == (0, 0)


@pytest.mark.asyncio
async def test_the_gaps_travel_with_the_rows() -> None:
    """A hole in the feed is not an event, and it must not be lost on the way through here.

    It is rendered WHERE it happened, so it travels as the interval telemetry recorded — this
    composition only forwards it, and a forwarder that drops it is the quietest way to make a
    session with lost events look like a session that was simply quiet.
    """
    telemetry = TelemetryFeedDouble(
        _feed(
            _delivery(),
            gaps=[
                TimelineGap(
                    first_at=Timestamp(seconds=10),
                    last_at=Timestamp(seconds=20),
                    event_count=9,
                    reason="queue_full",
                ),
            ],
        ),
    )
    graph = GraphCandidatesDouble([])

    feed = await _build(telemetry, graph)

    assert [(gap.event_count, gap.reason) for gap in feed.gaps] == [(9, "queue_full")]


@pytest.mark.asyncio
async def test_the_feed_names_the_projects_its_addresses_belong_to() -> None:
    """Whose addresses are in this feed — including a project that answered nothing.

    The gateway decides who may read which project's titles, and it can only judge projects
    it has been told about. Reading them off the RESOLVED names alone would miss exactly the
    interesting one: a deleted project resolves nothing, so its addresses would be reported
    as entries that no longer exist — blaming the entry for the project's absence. Measured
    on session `760c812d`, whose rows name `a056cbdf`, a project that has been deleted.
    """
    here = f"{PROJECT}::knowledge/note/here"
    gone_project = "a056cbdf-24a5-4490-848c-dcaabc3430f6"
    telemetry = TelemetryFeedDouble(
        _feed(
            _delivery(
                safe_identifier(here),
                safe_identifier(f"{gone_project}::knowledge/note/whatever"),
            ),
        ),
    )
    graph = GraphCandidatesDouble([(here, "Here", "note")])

    feed = await _build(telemetry, graph)

    assert sorted(feed.projects) == sorted([PROJECT, gone_project]), (
        "a project whose addresses the feed carries is not named, so nothing downstream can "
        "say anything about it"
    )
