"""Who a session is and when it starts and ends: the agent_session boundaries, their closing — by
root id with its resumed continuations, or for staleness — and the client session an MCP session
belongs to.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from sqlalchemy import (
    false,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.session_link import LINK_WINDOW_SECONDS, decide_link
from ai_council_telemetry.storage.common import _TRANSIENT_DB_ERRORS, _rowcount
from ai_council_telemetry.storage.models import (
    AgentSession,
    IngestGap,
    McpToolCall,
    SessionLink,
)

#: What mcp-server's boundary detector appends when a session speaks again after a pause
#: (`mcp_server/telemetry/session.py`): `<id>-resumed-<n>`, the same conversation.
_RESUMED_INFIX = "-resumed-"


def _session_and_its_continuations(column: Any, root_session_id: str) -> Any:  # noqa: ANN401 — SQLAlchemy column expression
    """``root_session_id`` itself and every ``<root>-resumed-<n>`` derived from it.

    Matched as a PREFIX with the LIKE metacharacters escaped: unescaped, a `_` in the root
    matches any character and a `%` any run of them, so one session's rows would answer for
    another's. An empty root is no session and matches nothing — `-resumed-1` is not its
    continuation.
    """
    if not root_session_id:
        return false()
    return or_(
        column == root_session_id,
        column.startswith(f"{root_session_id}{_RESUMED_INFIX}", autoescape=True),
    )


class SessionStorage:
    """Session boundaries, closing and client-session linking, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def upsert_session_boundary(
        self,
        *,
        session_id: str,
        kind: str,
        at: datetime,
        project_id: str | None = None,
        user_id: str | None = None,
        company_id: str | None = None,
        user_name: str | None = None,
        client_name: str | None = None,
        git_head: str | None = None,
        git_status: list[str] | None = None,
        feature_flags: dict[str, Any] | None = None,
    ) -> None:
        """Upsert an agent_session row from a START/HEARTBEAT/END event.

        - START creates the row (ignoring conflicts — a second START on the
          same session_id is a no-op and does not overwrite git_head_start).
        - HEARTBEAT updates ``last_activity_at``.
        - END sets ``ended_at``, ``git_head_end``, ``git_status_end``.

        The set of files edited during a session is not stored on this row.
        It is derived on read from ``client_hook_event`` rows with
        ``event_type = 'file_edit'`` — see ``find_sessions_needing_outcome``
        and ``list_active_sessions``.
        """
        kind_norm = kind.upper()
        async with self._session_factory() as session:
            if kind_norm == "START":
                stmt = pg_insert(AgentSession).values(
                    session_id=session_id,
                    project_id=project_id,
                    user_id=user_id,
                    company_id=company_id,
                    user_name=user_name,
                    client_name=client_name,
                    started_at=at,
                    last_activity_at=at,
                    git_head_start=git_head,
                    git_status_start=git_status,
                    feature_flags_snapshot=feature_flags,
                )
                # A re-START keeps the row's origin (git_head_start, started_at)
                # but CLEARS ``ended_at``: a session that is starting is not a
                # session that has ended, and leaving the stamp made the row lie
                # about itself. Two independent closers exist — mcp-server's
                # 30-minute in-memory scanner and the 60-minute DB sweeper — and
                # neither knows the work resumed, so a row closed by one kept
                # bumping ``last_activity_at`` under the other. Measured on the
                # dev stand 2026-08-18: 159 rows whose last activity was AFTER
                # their recorded end, i.e. live sessions that every "active"
                # list had already dropped.
                stmt = stmt.on_conflict_do_update(
                    index_elements=[AgentSession.session_id],
                    set_={"last_activity_at": at, "ended_at": None},
                )
                await session.execute(stmt)
            elif kind_norm == "HEARTBEAT":
                await session.execute(
                    update(AgentSession)
                    .where(AgentSession.session_id == session_id)
                    .values(last_activity_at=at),
                )
            elif kind_norm == "END":
                await session.execute(
                    update(AgentSession)
                    .where(AgentSession.session_id == session_id)
                    .values(
                        ended_at=at,
                        last_activity_at=at,
                        git_head_end=git_head,
                        git_status_end=git_status,
                    ),
                )
            else:
                raise ValueError(f"unknown session boundary kind: {kind}")
            await session.commit()

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def close_sessions_by_root_id(
        self,
        *,
        root_session_id: str,
        at: datetime,
    ) -> int:
        """Close every open ``agent_session`` whose id derives from ``root_session_id``.

        Claude Code emits ``SessionEnd`` with the original session_id (no
        ``-resumed-N`` suffix). The boundary detector inside mcp-server
        may have allocated several derivative rows (``foo``,
        ``foo-resumed-1``, ``foo-resumed-2``) that all represent activity
        for the same underlying user session. A single SessionEnd hook
        should close all of them; otherwise phantoms accumulate.

        Returns the number of rows whose ``ended_at`` was flipped from
        NULL to ``at``. Already-closed rows are skipped (no-op).
        Idempotent under retry.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(AgentSession)
                .where(
                    AgentSession.ended_at.is_(None),
                    _session_and_its_continuations(AgentSession.session_id, root_session_id),
                )
                .values(
                    ended_at=at,
                    last_activity_at=func.greatest(
                        AgentSession.last_activity_at, at,
                    ),
                ),
            )
            await session.commit()
            return _rowcount(result)

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def close_stale_sessions(
        self,
        *,
        inactivity_minutes: int = 60,
        at: datetime,
    ) -> int:
        """Close every open ``agent_session`` whose ``last_activity_at`` is older than the cutoff.

        Defense-in-depth sweeper for orphans the SessionEnd hook missed
        (mcp-server crash, hook delivery failure, headless client). The
        scheduled Temporal workflow ``CloseStaleSessionsWorkflow`` calls
        this every 15 minutes via the ``CloseStaleSessions`` RPC.

        ``at`` is passed in (not derived from ``NOW()``) so callers can
        supply a deterministic clock in tests; the cutoff is computed
        as ``at - inactivity_minutes``.
        """
        cutoff = at - timedelta(minutes=inactivity_minutes)
        async with self._session_factory() as session:
            result = await session.execute(
                update(AgentSession)
                .where(
                    AgentSession.ended_at.is_(None),
                    AgentSession.last_activity_at < cutoff,
                )
                .values(ended_at=at),
            )
            await session.commit()
            return _rowcount(result)

    async def link_client_session(
        self,
        *,
        client_session_id: str,
        tool_name: str,
        observed_at: datetime,
    ) -> tuple[bool, str, str]:
        """Tie a client (hook) session to its MCP transport session by co-observation.

        Returns ``(linked, mcp_session_id, reason)``. The DECISION lives in
        :func:`ai_council_telemetry.session_link.decide_link` so the ambiguity rule can be
        tested without a database — and the ambiguity rule is the part that matters: several
        agents run side by side, so a wrong link would attribute one agent's file edits to
        another agent's knowledge entries.

        An existing link is refreshed rather than duplicated, so a long session that stores
        knowledge repeatedly keeps exactly one row.
        """
        cutoff = observed_at - timedelta(seconds=LINK_WINDOW_SECONDS)
        async with self._session_factory() as session:
            rows = await session.execute(
                select(McpToolCall.session_id, McpToolCall.started_at).where(
                    McpToolCall.tool_name == tool_name,
                    McpToolCall.started_at >= cutoff,
                    McpToolCall.started_at <= observed_at,
                ),
            )
            candidates = [(sid, at) for sid, at in rows.all() if sid and at]

            # Which of those candidates existed BEFORE this window — the evidence that a
            # candidate is a durable session rather than a single coincidence. Asked as one
            # grouped query over the candidate ids, not per candidate: the window rarely holds
            # more than a couple, but a per-id round trip on the busiest tool in the install
            # (27k calls on `get_knowledge`) is a cost with no ceiling.
            #
            # NOT bounded by a lookback horizon. A horizon would be a constant chosen without a
            # measurement, and the only thing it could buy is speed at the price of refusing a
            # transport that happened to be quiet for a while.
            candidate_ids = {sid for sid, _ in candidates}
            seen_before: set[str] = set()
            if candidate_ids:
                earlier = await session.execute(
                    select(McpToolCall.session_id)
                    .where(
                        McpToolCall.session_id.in_(candidate_ids),
                        McpToolCall.started_at < cutoff,
                    )
                    .group_by(McpToolCall.session_id),
                )
                seen_before = {sid for (sid,) in earlier.all() if sid}

            # Was a producer KNOWN to be throwing events away over this window? A dropped
            # `mcp_tool_call` removes a candidate, and removing a candidate is exactly what
            # turns an ambiguous window into a unique one — so the coverage signal this
            # surface owes is a REFUSAL rather than a number (AF-371).
            #
            # Matched on the EVENT axis, which is what `first_at`/`last_at` are for, with
            # `reported_at` as the fallback for a gap whose events were never stamped:
            # leaving those out would answer "nothing was lost" from the one row that exists
            # to say otherwise.
            #
            # NOT filtered by `source`, and not by company. The candidate query above is
            # unscoped, so the coverage question has to be asked over the same population —
            # narrowing one side while the other stays wide asks about a different set. A
            # source filter would also be a hand-kept list of which producers feed
            # `mcp_tool_call`, and getting that list wrong points the one forbidden way:
            # towards a link that should not have been written.
            gap_in_window = (
                await session.execute(
                    select(IngestGap.id)
                    .where(
                        func.coalesce(IngestGap.last_at, IngestGap.reported_at) >= cutoff,
                        func.coalesce(IngestGap.first_at, IngestGap.reported_at)
                        <= observed_at,
                    )
                    .limit(1),
                )
            ).scalar_one_or_none() is not None

            decision = decide_link(
                candidates=candidates,
                observed_at=observed_at,
                seen_before=seen_before,
                gap_in_window=gap_in_window,
            )
            if not decision.linked:
                return False, "", decision.reason

            await session.execute(
                pg_insert(SessionLink)
                .values(
                    client_session_id=client_session_id,
                    mcp_session_id=decision.mcp_session_id,
                    evidence_tool=tool_name,
                    linked_at=observed_at,
                )
                .on_conflict_do_update(
                    index_elements=[SessionLink.client_session_id],
                    set_={
                        "mcp_session_id": decision.mcp_session_id,
                        "evidence_tool": tool_name,
                        "linked_at": observed_at,
                    },
                ),
            )
            await session.commit()
        return True, decision.mcp_session_id, ""
