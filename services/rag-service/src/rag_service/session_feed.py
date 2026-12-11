"""One session's feed, composed: the rows telemetry recorded and the entries they name.

## Why the composition is here

Telemetry keeps `<pid>::knowledge/<type>/h<digest>` and never a title — a title is project
content and `client_hook_event`'s contract forbids content (AM-2.2). So the feed's rows are
hashed addresses, and SOMEBODY has to join them to the entries they name.

Not telemetry-service: it calls neither graph-service nor rag-service, and giving it either
would turn the instrument into a reader of the thing it measures. Not the api-gateway: joining
two sources is business logic, which "No smart API gateway" keeps out of it. rag-service already
holds exactly this pair of clients for the most-read panel (`build_access_report`), so this is
the same shape asked a different question.

## What this changed, and what it cost

Until 2026-10-15 the join was started by the BROWSER: the page fetched the timeline, collected
the addresses and asked a second endpoint to resolve them, in chunks of 400. A reader saw the
feed twice — once with digests, once with names — and on the largest session the second frame
took about twenty seconds. Composing here makes the answer whole: one request, one frame.

The price, stated because it is a real one: the first open of a project waits for its candidate
lists — the narrow read of its entries (`knowledge_access.knowledge_candidates`) and its rules —
instead of showing rows without names. `CANDIDATES_HELD_FOR_S` in `knowledge_access` holds them,
so the feed's own ten-second poll, a reload, and any other session of the same project are
answered from them. What the pull costs and why the hold is 120 s are measured in
`knowledge/decision/60b2b7b8fb43404194610a1fc3beace5`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_council_proto.ai_council.common.v1 import TenantScope
from ai_council_proto.ai_council.telemetry.v1 import TimelineEntry, TimelineGap

from rag_service.knowledge_access import ResolvedAddress, resolve_feed_addresses


@dataclass(frozen=True)
class SessionFeed:
    """Everything one request about a session answers.

    The names travel as their OWN list rather than inside each row: an address repeats across
    the feed — 8 578 rows carried 1 881 distinct addresses on the largest session measured —
    and a title copied into every row would multiply the answer about tenfold.

    `vanished` and `unresolvable_kind` stay separate for the reason they are separate in the
    resolver: "the entry this address names is gone" is a claim about the world, and "this is
    an address of a kind I do not read" is a statement about me. A reader that cannot tell them
    apart prints the first for both.
    """

    session_id: str
    entries: list[TimelineEntry]
    gaps: list[TimelineGap]
    names: list[ResolvedAddress] = field(default_factory=list)
    vanished: list[str] = field(default_factory=list)
    unresolvable_kind: list[str] = field(default_factory=list)
    #: The projects whose addresses these rows carry — ALL of them, including one that
    #: resolved nothing. Whoever decides who may read a project's titles can only judge
    #: projects it has been told about, and the interesting one is exactly the project that
    #: answered nothing: a DELETED project resolves no candidates, so without this its
    #: addresses would be reported as entries that no longer exist, blaming the entry for
    #: the project's absence.
    projects: list[str] = field(default_factory=list)
    #: Where this page sits in the session, and how long the session is — carried through from
    #: telemetry untouched. The names belong to THIS page's addresses: resolving a whole
    #: session in order to name a page of it would undo what the page bought.
    older_cursor: str = ""
    newer_cursor: str = ""
    total_entries: int = 0


def addresses_by_project(entries: list[TimelineEntry]) -> dict[str, list[str]]:
    """Every distinct address the rows carry, under the project each belongs to.

    The project comes from the address itself (`<project>::…`), not from the session: a
    session's rows routinely name another project's entries — four projects in one feed on the
    stand — and resolving one project's address against another's candidates would report a
    live entry as deleted.

    WHICH attributes hold addresses is read off the row (`address_keys`, ADR-205 amendment
    2026-10-15), never from a list kept here: the vocabulary of hook events declares it, and a
    list in a reader is a thing somebody has to remember.
    """
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for entry in entries:
        for key in entry.address_keys or []:
            for address in str((entry.attributes or {}).get(key, "")).split(","):
                if not address or address in seen:
                    continue
                seen.add(address)
                project, separator, _ = address.partition("::")
                if not separator:
                    continue
                out.setdefault(project, []).append(address)
    return out


async def build_session_feed(
    *,
    telemetry_host: str,
    graph_host: str,
    session_id: str,
    scope: TenantScope,
    limit: int = 0,
    before: str = "",
    after: str = "",
) -> SessionFeed:
    """Fetch the session's rows and resolve, per project, the addresses they carry.

    One plain unary call to telemetry and, per project named in the feed, one resolve against
    that project's held candidate list — so a feed of nineteen thousand addresses costs the
    same pull as a feed of ten. The resolve is in-process (8 ms per 400 addresses measured),
    which is why nothing here chunks: chunking existed only because the old road crossed HTTP.

    The tenant lens travels to telemetry as given; the candidate lists are read WITHOUT a
    caller, as the most-read panel reads them, so this answers for the project rather than for
    a person. Who may SEE a project's titles is decided by the gateway, which owns
    authorisation and strips the names of a project the caller may not read.
    """
    from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
        GetSessionTimelineRequest,
        TelemetryServiceStub,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
    )

    telemetry, channel = create_stub(TelemetryServiceStub, telemetry_host)
    try:
        timeline = await telemetry.get_session_timeline(
            # The page travels as the caller stated it; telemetry owns the default and the
            # cap, so no second answer to that question is given here.
            GetSessionTimelineRequest(
                session_id=session_id,
                scope=scope,
                limit=limit,
                before=before,
                after=after,
            ),
        )
    finally:
        await close_channel_safely(channel)

    entries = list(timeline.entries)
    names: list[ResolvedAddress] = []
    vanished: list[str] = []
    unresolvable: list[str] = []
    by_project = addresses_by_project(entries)
    for project, addresses in by_project.items():
        resolved, gone, other_kind = await resolve_feed_addresses(
            graph_host=graph_host, project_id=project, addresses=addresses,
        )
        names.extend(resolved)
        vanished.extend(gone)
        unresolvable.extend(other_kind)

    return SessionFeed(
        session_id=timeline.session_id or session_id,
        entries=entries,
        # Forwarded, not counted: everything walking `entries` counts things that HAPPENED, so
        # a gap folded in there would be counted as an event — and a gap dropped here makes a
        # session that lost events look like a session that was quiet.
        gaps=list(timeline.gaps),
        names=names,
        vanished=vanished,
        unresolvable_kind=unresolvable,
        projects=list(by_project),
        older_cursor=timeline.older_cursor,
        newer_cursor=timeline.newer_cursor,
        total_entries=timeline.total_entries,
    )
