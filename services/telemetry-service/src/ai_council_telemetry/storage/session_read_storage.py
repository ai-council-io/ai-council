"""What MCP Live reads about sessions: the active sessions with their live counters, a session's
time span, and its feed, read a page at a time.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ai_council_shared.hook_events import HookEvent, identifier_keys_for
from sqlalchemy import (
    Select,
    and_,
    func,
    or_,
    select,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute

from ai_council_telemetry.storage.models import (
    AgentSession,
    ClientHookEvent,
    McpToolCall,
    SessionLink,
)
from ai_council_telemetry.timeline_cursor import (
    DEFAULT_TIMELINE_PAGE,
    HOOK_EVENT_RANK,
    MAX_TIMELINE_PAGE,
    TOOL_CALL_RANK,
    Cursor,
    encode_cursor,
    parse_cursor,
)


@dataclass(frozen=True)
class TimelinePage:
    """One page of a session's feed, and what lies on either side of it.

    `total` is the whole session, not the page: a reader shown 200 of 8 658 rows must be able
    to see that, or a bounded read looks exactly like a short session.

    An empty cursor means there is nothing further that way — NOT "ask again without one",
    which would answer with the newest page and read as success.
    """

    entries: list[TimelineEntry]
    total: int
    older_cursor: str = ""
    newer_cursor: str = ""


@dataclass(frozen=True)
class TimelineEntry:
    """Single row on a session timeline (ordered by ``at``)."""

    at: datetime
    kind: str  # "tool_call" / "hook_event"
    label: str
    duration_ms: int
    success: bool
    attributes: dict[str, str]
    # WHICH of those attributes hold hashed entry addresses, said by the code that put them
    # there (ADR-205, amendment 2026-10-15). The feed resolves an address to the entry's name,
    # and it used to pick the keys to try from a list kept in the UI — a list that had already
    # missed `delivered`, `addressed` and the four render tiers, so those rows went on showing
    # digests. The vocabulary already declares each event type's identifier keys, so the row
    # answers from it and no reader keeps a list.
    address_keys: tuple[str, ...] = ()
    #: This row's place in the feed's total order — `(at, source rank, id)`, encoded
    #: (`timeline_cursor`). A reader hands it back to ask for the page before or after it, and
    #: uses it as the row's identity: `at` alone is not one, because a hook event and the call
    #: it describes routinely share a microsecond.
    cursor: str = ""


@dataclass(frozen=True)
class ActiveSessionRow:
    """A single active agent_session row plus derived live counters.

    Two counters are computed on read against partitioned tables:

    - ``edited_files_count`` — DISTINCT ``payload->>'file_path'`` from
      ``client_hook_event`` rows where ``event_type = 'file_edit'`` and the
      event falls within ``[started_at, last_activity_at]``.
    - ``tool_calls_so_far`` — total ``mcp_tool_call`` rows whose ``session_id``
      matches the agent session. No time window is applied: the session_id is
      issued per agent run and uniquely identifies all calls belonging to it,
      so the partition index ``ix_mcp_tool_call_session_started`` is enough to
      bound the scan cost.
    - ``latency_p50_ms`` / ``latency_p95_ms`` / ``latency_max_ms`` — percentile
      and max ``duration_ms`` of MCP tool calls in the session. Zero when the
      session has no recorded tool calls yet.
    """

    session_id: str
    project_id: str | None
    user_id: str | None
    user_name: str | None
    client_name: str | None
    started_at: datetime
    last_activity_at: datetime
    edited_files_count: int
    tool_calls_so_far: int
    latency_p50_ms: int
    latency_p95_ms: int
    latency_max_ms: int


class SessionReadStorage:
    """The session reads of MCP Live, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def list_active_sessions(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Sequence[ActiveSessionRow]:
        """List sessions where ``ended_at IS NULL``, newest first.

        Counters are derived on the fly:

        - ``edited_files_count`` — DISTINCT ``payload->>'file_path'`` of
          ``client_hook_event`` rows with ``event_type = 'file_edit'`` whose
          ``occurred_at`` falls within the session's
          ``[started_at, last_activity_at]`` window.
        - ``tool_calls_so_far`` — count of ``mcp_tool_call`` rows by
          ``session_id``. No time-window filter — session_id is unique per
          agent run.
        - ``latency_p50_ms`` / ``latency_p95_ms`` / ``latency_max_ms`` —
          percentiles and max of ``mcp_tool_call.duration_ms`` for the same
          session_id. Zero when the session has no tool calls yet.

        All four MCP-derived fields share a single LATERAL aggregate to keep
        the partitioned table scanned at most once per active session.
        """
        edit_file_path = ClientHookEvent.payload["file_path"].as_string()
        edits_subq = (
            select(func.count(func.distinct(edit_file_path)))
            .where(
                ClientHookEvent.event_type == HookEvent.FILE_EDIT,
                ClientHookEvent.occurred_at >= AgentSession.started_at,
                ClientHookEvent.occurred_at <= AgentSession.last_activity_at,
                ClientHookEvent.session_id == AgentSession.session_id,
            )
            .correlate(AgentSession)
            .scalar_subquery()
        )

        tool_stats = (
            select(
                func.count(McpToolCall.id).label("call_count"),
                func.coalesce(
                    func.percentile_cont(0.5).within_group(
                        McpToolCall.duration_ms.asc(),
                    ),
                    0,
                ).label("p50"),
                func.coalesce(
                    func.percentile_cont(0.95).within_group(
                        McpToolCall.duration_ms.asc(),
                    ),
                    0,
                ).label("p95"),
                func.coalesce(func.max(McpToolCall.duration_ms), 0).label("max_ms"),
            )
            .where(McpToolCall.session_id == AgentSession.session_id)
            .correlate(AgentSession)
            .lateral("tool_stats")
        )

        async with self._session_factory() as session:
            stmt = (
                select(
                    AgentSession.session_id,
                    AgentSession.project_id,
                    AgentSession.user_id,
                    AgentSession.user_name,
                    AgentSession.client_name,
                    AgentSession.started_at,
                    AgentSession.last_activity_at,
                    func.coalesce(edits_subq, 0).label("edited_files_count"),
                    tool_stats.c.call_count,
                    tool_stats.c.p50,
                    tool_stats.c.p95,
                    tool_stats.c.max_ms,
                )
                .select_from(AgentSession)
                .join(tool_stats, true())
                .where(AgentSession.ended_at.is_(None))
                .order_by(AgentSession.last_activity_at.desc())
                .offset(offset)
                .limit(limit)
            )
            if project_id:
                stmt = stmt.where(AgentSession.project_id == project_id)
            # ADR-041 phase 7.4: non-admin callers carry a company; NULL/legacy rows
            # are excluded for them (admin passes None → sees everything).
            if company_id:
                stmt = stmt.where(AgentSession.company_id == company_id)
            result = await session.execute(stmt)
            return [
                ActiveSessionRow(
                    session_id=row.session_id,
                    project_id=str(row.project_id) if row.project_id else None,
                    user_id=str(row.user_id) if row.user_id else None,
                    user_name=row.user_name,
                    client_name=row.client_name,
                    started_at=row.started_at,
                    last_activity_at=row.last_activity_at,
                    edited_files_count=int(row.edited_files_count or 0),
                    tool_calls_so_far=int(row.call_count or 0),
                    latency_p50_ms=int(row.p50 or 0),
                    latency_p95_ms=int(row.p95 or 0),
                    latency_max_ms=int(row.max_ms or 0),
                )
                for row in result.all()
            ]

    async def _session_ids_in_scope(
        self,
        session: AsyncSession,
        session_id: str,
        *,
        company_id: str | None = None,
    ) -> set[str] | None:
        """Every id this session writes under, or ``None`` when the caller may not see it.

        One Claude Code session writes two ids — tool calls under the MCP transport's,
        file events under Claude Code's own — so the sibling is resolved in EITHER
        direction and the caller never has to know which namespace its id came from.

        ADR-041 phase 7.4: with ``company_id`` set (a non-admin caller) a session outside
        that tenant answers ``None``, which every caller must render as *nothing here*
        — hiding its existence rather than reporting a refusal.

        Extracted because two readers now need the same answer, and two copies of a
        tenant gate is one copy that stops being updated.
        """
        siblings = await session.execute(
            select(SessionLink.client_session_id, SessionLink.mcp_session_id).where(
                or_(
                    SessionLink.client_session_id == session_id,
                    SessionLink.mcp_session_id == session_id,
                ),
            ),
        )
        session_ids = {session_id}
        for client_sid, mcp_sid in siblings.all():
            session_ids.update({client_sid, mcp_sid})
        if company_id:
            owner = await session.execute(
                select(AgentSession.company_id).where(
                    AgentSession.session_id == session_id,
                ),
            )
            row = owner.first()
            if row is None or row[0] != company_id:
                return None
        return session_ids

    async def session_span(
        self, session_id: str, *, company_id: str | None = None,
    ) -> tuple[datetime, datetime] | None:
        """When this session began and when it was last seen — or ``None``.

        Read from ``agent_session`` and NOT derived from the session's own timeline,
        and that is the whole point of the method. A session whose first tool calls
        were dropped has a timeline that starts AFTER the loss, so a span taken from
        the entries excludes exactly the gap the reader needs to be told about — the
        containment-versus-overlap error arriving from a third direction. The boundary
        rows come from a different producer and survive a tool-call gap.

        It also answers for a session whose timeline is EMPTY, which is the sharpest
        case there is: a session that lost everything looks identical to one that did
        nothing, and only its recorded span can place a gap against it.

        ``None`` means the session is unknown or outside the caller's tenant. It is not
        zero and not "now": a caller that cannot learn the span must say so rather than
        answer over a range it invented.
        """
        async with self._session_factory() as session:
            session_ids = await self._session_ids_in_scope(
                session, session_id, company_id=company_id,
            )
            if session_ids is None:
                return None
            row = (
                await session.execute(
                    select(
                        func.min(AgentSession.started_at),
                        func.max(
                            func.coalesce(
                                AgentSession.ended_at, AgentSession.last_activity_at,
                            ),
                        ),
                    ).where(AgentSession.session_id.in_(session_ids)),
                )
            ).first()
        if row is None or row[0] is None:
            return None
        # A session still open has no `ended_at`; `last_activity_at` is the latest
        # moment anything is known to have happened, so the span never claims the
        # session reached further than the evidence does.
        return row[0], row[1] or row[0]

    async def get_session_timeline(
        self,
        session_id: str,
        *,
        company_id: str | None = None,
        limit: int | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> TimelinePage:
        """One PAGE of the merged, time-ordered feed of tool calls and hook events.

        ADR-041 phase 7.4: when ``company_id`` is set (non-admin caller), the timeline is gated on
        the session's tenant — a session outside the caller's company (or a legacy session with
        no company) returns an empty page, hiding its existence.

        Both halves of a Claude Code session are included when a link exists. One session writes
        two ids — tool calls under the MCP transport's, file events under Claude Code's own — so
        asking for either used to return half a timeline: the MCP session showed tool calls with
        no file activity, the client session showed the reverse. Whichever id is asked for, the
        other's rows are folded in.

        ## Why a page, and which one

        Measured 2026-10-15: the largest session here holds 8 658 rows, and every poll of an
        open panel fetched, converted and shipped all of them. The default page is the END of
        the feed, because a trail is read like a log — what happened last is what the reader
        opened it for — and ``before`` walks backwards from there. ``after`` is the other road:
        the open page polls with it and is handed only what is new, so a feed already on screen
        costs nothing to keep current.

        The over-fetch is deliberate: each table is asked for one row more than the page, which
        is what lets the merge say whether anything lies beyond it WITHOUT a second query. Rows
        beyond that are never read.
        """
        page_size = max(1, min(limit or DEFAULT_TIMELINE_PAGE, MAX_TIMELINE_PAGE))
        cursor = parse_cursor(after) if after else (parse_cursor(before) if before else None)
        # `after` reads forward from the cursor, everything else reads backward from the end.
        forward = after is not None and after != ""

        async with self._session_factory() as session:
            session_ids = await self._session_ids_in_scope(
                session, session_id, company_id=company_id,
            )
            if session_ids is None:
                return TimelinePage(entries=[], total=0)
            total = await self._timeline_total(session, session_ids)
            tool_rows = await session.execute(
                self._timeline_page_query(
                    select(
                        McpToolCall.id,
                        McpToolCall.started_at,
                        McpToolCall.tool_name,
                        McpToolCall.duration_ms,
                        McpToolCall.success,
                        McpToolCall.error_type,
                        # The entries the call itself named. Without this column the feed cannot
                        # show the one distinction it exists for: what arrived UNASKED (the hook
                        # rows) against what the agent FETCHED (these). A background session runs
                        # no hooks at all, so it read as "only tool calls" with its knowledge
                        # invisible — 636 of 679 `get_knowledge` calls of the ticket-distill
                        # sessions carried identifiers nothing rendered (measured 2026-09-29,
                        # `knowledge/note/df01b292094f41158426b76ee9fde1d1`).
                        McpToolCall.delivered_knowledge,
                    ).where(McpToolCall.session_id.in_(session_ids)),
                    at_col=McpToolCall.started_at,
                    id_col=McpToolCall.id,
                    rank=TOOL_CALL_RANK,
                    cursor=cursor,
                    forward=forward,
                    page_size=page_size,
                ),
            )
            hook_rows = await session.execute(
                self._timeline_page_query(
                    select(
                        ClientHookEvent.id,
                        ClientHookEvent.occurred_at,
                        ClientHookEvent.event_type,
                        ClientHookEvent.payload,
                    ).where(ClientHookEvent.session_id.in_(session_ids)),
                    at_col=ClientHookEvent.occurred_at,
                    id_col=ClientHookEvent.id,
                    rank=HOOK_EVENT_RANK,
                    cursor=cursor,
                    forward=forward,
                    page_size=page_size,
                ),
            )

        # Each row with the key it sorts by, so the merge reads the order rather than
        # re-parsing the cursor it just wrote.
        candidates: list[tuple[tuple[datetime, int, int], TimelineEntry]] = []
        for row_id, at, tool_name, duration_ms, success, error_type, knowledge in tool_rows:
            attrs: dict[str, str] = {}
            if error_type:
                attrs["error_type"] = error_type
            # NAMED, never "delivered": these identifiers say the CALL named the entries, and
            # the tools producing them differ in what that means — `get_knowledge` and
            # `brief_me_on` hand bodies over, `list_knowledge` and `store_knowledge` only name
            # them. One honest word covers both, and the surface rendering it must not promote
            # it to "the agent read this".
            #
            # An empty list is left OUT rather than sent as an empty string: every call has
            # carried at least `[]` since migration 010, so a key present on every row would
            # make "this call named nothing" and "this call was not about knowledge" the same
            # cell. This is the Python reading of `TOOL_DELIVERS_KNOWLEDGE`, which draws the
            # same distinction on the SQL side and for the same reason.
            named = ""
            if knowledge:
                named = ",".join(str(item) for item in knowledge)
                attrs["knowledge_named"] = named
            candidates.append(
                ((at, TOOL_CALL_RANK, row_id), TimelineEntry(
                    at=at,
                    kind="tool_call",
                    label=tool_name,
                    duration_ms=int(duration_ms or 0),
                    success=bool(success),
                    attributes=attrs,
                    # Said by the code that put the key there, so the reader needs no list
                    # of its own: these addresses are resolvable to entry names.
                    address_keys=("knowledge_named",) if named else (),
                    cursor=encode_cursor(at=at, rank=TOOL_CALL_RANK, row_id=row_id),
                )),
            )
        for row_id, at, event_type, payload in hook_rows:
            attrs = {str(k): str(v) for k, v in (payload or {}).items()}
            candidates.append(
                ((at, HOOK_EVENT_RANK, row_id), TimelineEntry(
                    at=at,
                    kind="hook_event",
                    label=event_type,
                    duration_ms=0,
                    success=True,
                    attributes=attrs,
                    # From the vocabulary, not from a list here or in the UI: every
                    # CLIENT- and SERVER-origin type already declares which of its payload
                    # keys hold identifiers, which is exactly the question the feed asks
                    # when it turns an address into a name. Only the keys this row actually
                    # carries are named — a key the payload never had would send the reader
                    # looking for an address that does not exist.
                    address_keys=tuple(
                        key for key in identifier_keys_for(event_type) if key in attrs
                    ),
                    cursor=encode_cursor(at=at, rank=HOOK_EVENT_RANK, row_id=row_id),
                )),
            )
        candidates.sort(key=lambda pair: pair[0])
        page = self._timeline_page(
            [entry for _, entry in candidates],
            page_size=page_size,
            forward=forward,
            has_cursor=cursor is not None,
        )
        return dataclasses.replace(page, total=total)

    @staticmethod
    def _timeline_page_query(
        stmt: Select[Any],
        *,
        at_col: InstrumentedAttribute[datetime],
        id_col: InstrumentedAttribute[int],
        rank: int,
        cursor: Cursor | None,
        forward: bool,
        page_size: int,
    ) -> Select[Any]:
        """One table's share of the page: its nearest ``page_size + 1`` rows past the cursor.

        The predicate is written per table because the order's middle term — which table a row
        came from — is a CONSTANT here, so the three-term comparison collapses to a cheap one
        the index can use. A row of a lower-ranked table at the cursor's own instant is still
        older than the cursor; one of a higher-ranked table is not.
        """
        if cursor is not None:
            if rank == cursor.rank:
                past = (
                    or_(at_col > cursor.at, and_(at_col == cursor.at, id_col > cursor.row_id))
                    if forward
                    else or_(
                        at_col < cursor.at,
                        and_(at_col == cursor.at, id_col < cursor.row_id),
                    )
                )
            elif (rank < cursor.rank) != forward:
                past = at_col <= cursor.at if not forward else at_col >= cursor.at
            else:
                past = at_col < cursor.at if not forward else at_col > cursor.at
            stmt = stmt.where(past)
        order = (at_col.asc(), id_col.asc()) if forward else (at_col.desc(), id_col.desc())
        return stmt.order_by(*order).limit(page_size + 1)

    @staticmethod
    def _timeline_page(
        candidates: list[TimelineEntry],
        *,
        page_size: int,
        forward: bool,
        has_cursor: bool,
    ) -> TimelinePage:
        """Cut the merged candidates down to the page, and say what is on either side.

        What lies beyond is answered by the over-fetch, not by a count: more candidates than
        the page means at least one more row that way. On the other side the answer is the
        cursor itself — a reader paging backwards came FROM a row, so rows newer than this
        page exist by construction.
        """
        more_that_way = len(candidates) > page_size
        entries = candidates[:page_size] if forward else candidates[-page_size:]
        has_older = (has_cursor and forward) or (more_that_way and not forward)
        has_newer = (has_cursor and not forward) or (more_that_way and forward)
        return TimelinePage(
            entries=entries,
            total=0,  # filled by the caller, which holds the session's own count
            older_cursor=entries[0].cursor if entries and has_older else "",
            newer_cursor=entries[-1].cursor if entries and has_newer else "",
        )

    @staticmethod
    async def _timeline_total(session: AsyncSession, session_ids: set[str]) -> int:
        """Every row of the session, so a bounded page can say what it is a part of."""
        calls = await session.scalar(
            select(func.count())
            .select_from(McpToolCall)
            .where(McpToolCall.session_id.in_(session_ids)),
        )
        hooks = await session.scalar(
            select(func.count())
            .select_from(ClientHookEvent)
            .where(ClientHookEvent.session_id.in_(session_ids)),
        )
        return int(calls or 0) + int(hooks or 0)
