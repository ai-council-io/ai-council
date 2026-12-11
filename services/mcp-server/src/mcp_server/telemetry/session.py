"""Session boundary detection.

Responsibilities:

1. On first event for a previously-unseen ``session_id`` → send
   ``RecordSessionBoundary(kind=START)``.
2. On subsequent events → update in-memory ``last_activity_at``.
3. Background scan every 60 s: sessions with no activity for more than
   ``heartbeat_timeout`` (default 30 min) → send ``kind=END`` and mark closed.
4. Resume semantics: if a closed session_id receives a new event, log a
   WARNING, synthesise ``{session_id}-resumed-{n}`` and emit a fresh START
   under that new ID. The outcome of the original closed session is **not**
   recomputed (explicit compromise per roadmap 0.C).
5. :meth:`stop` sends END for all still-open sessions before shutdown.

Note: telemetry RPCs are sent directly via ``telemetry_stub`` (not through
the dispatcher) because boundaries are low-volume structured events, unlike
the high-volume tool-call stream.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai_council_proto.ai_council.telemetry.v1 import (
        McpToolCallEvent,
        TelemetryServiceStub,
    )


logger = logging.getLogger(__name__)


@dataclass
class SessionState:
    session_id: str
    started_at: datetime
    last_activity_at: datetime
    closed: bool = False
    resumed_count: int = 0
    # While this state is closed, the id its caller's traffic is being routed
    # to. The caller never learns about the ``-resumed-N`` remap — it keeps
    # sending the ROOT id — so without this pointer every later call finds the
    # root closed and mints yet another session.
    active_alias: str | None = None
    client_name: str = ""
    user_id: str | None = None
    user_name: str | None = None
    # ADR-041 phase 7.4: tenant carried onto the agent_session START boundary.
    company_id: str | None = None
    call_count: int = 0
    feature_flags: dict[str, str] = field(default_factory=dict)


class SessionBoundaryDetector:
    """In-memory session tracker that emits START/END boundaries."""

    def __init__(
        self,
        telemetry_stub: TelemetryServiceStub | None,
        *,
        heartbeat_timeout: timedelta = timedelta(minutes=30),
        scan_interval_seconds: float = 60.0,
    ) -> None:
        self._stub = telemetry_stub
        self._heartbeat_timeout = heartbeat_timeout
        self._scan_interval = scan_interval_seconds
        self._sessions: dict[str, SessionState] = {}
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._lock = asyncio.Lock()

    @property
    def sessions(self) -> dict[str, SessionState]:
        """Read-only view of tracked sessions (for tests / introspection)."""
        return self._sessions

    # ------------------------------------------------------------------
    # Event entry point
    # ------------------------------------------------------------------

    async def handle_event(
        self,
        event: McpToolCallEvent,
        *,
        git_head: str = "",
        git_status: list[str] | None = None,
        feature_flags: dict[str, str] | None = None,
        user_name: str | None = None,
    ) -> str:
        """Register a tool-call event with the detector.

        Returns the (possibly-remapped) ``session_id`` that should be used
        when persisting this event. For the resume case the returned id is
        the synthesised ``-resumed-N`` suffix.
        """
        session_id = event.session_id or ""
        if not session_id:
            return ""
        now = datetime.now(UTC)

        async with self._lock:
            state = self._sessions.get(session_id)
            if state is None:
                state = SessionState(
                    session_id=session_id,
                    started_at=now,
                    last_activity_at=now,
                    client_name=event.client_name,
                    user_id=event.user_id or None,
                    user_name=user_name,
                    company_id=event.company_id or None,
                    call_count=1,
                    feature_flags=dict(feature_flags or {}),
                )
                self._sessions[session_id] = state
                await self._emit_start(
                    state, now, git_head=git_head, git_status=git_status,
                )
                return session_id

            if state.closed:
                # A resume already in progress: this call belongs to it. The
                # counter tracks GAPS, which is what it always meant — one
                # resumed session per real pause, not one per call. Without
                # this branch a single anonymous id forked 610 times on the dev
                # stand, every "session" holding exactly one tool call
                # (observed 2026-08-18 on the MCP Live page).
                alias = state.active_alias
                live = self._sessions.get(alias) if alias else None
                if live is not None and not live.closed:
                    live.last_activity_at = now
                    live.call_count += 1
                    return live.session_id

                # Resume: synthesise a new id and restart tracking.
                state.resumed_count += 1
                new_id = f"{session_id}-resumed-{state.resumed_count}"
                logger.warning(
                    "session %s reopened after close, remapping to %s",
                    session_id,
                    new_id,
                )
                resumed_state = SessionState(
                    session_id=new_id,
                    started_at=now,
                    last_activity_at=now,
                    client_name=event.client_name,
                    user_id=event.user_id or None,
                    user_name=user_name,
                    company_id=event.company_id or None,
                    call_count=1,
                    feature_flags=dict(feature_flags or {}),
                )
                self._sessions[new_id] = resumed_state
                state.active_alias = new_id
                await self._emit_start(
                    resumed_state, now, git_head=git_head, git_status=git_status,
                )
                return new_id

            state.last_activity_at = now
            state.call_count += 1
            return session_id

    # ------------------------------------------------------------------
    # Background loop
    # ------------------------------------------------------------------

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(), name="session-detector",
        )

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            self._task = None
        # Emit END for any still-open sessions.
        async with self._lock:
            now = datetime.now(UTC)
            for state in list(self._sessions.values()):
                if not state.closed:
                    await self._emit_end(state, now)
                    state.closed = True

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await asyncio.sleep(self._scan_interval)
            except asyncio.CancelledError:
                raise
            await self._scan_once()

    async def _scan_once(self) -> None:
        now = datetime.now(UTC)
        async with self._lock:
            for state in list(self._sessions.values()):
                if state.closed:
                    continue
                if now - state.last_activity_at >= self._heartbeat_timeout:
                    await self._emit_end(state, now)
                    state.closed = True

    # Exposed for tests: trigger a scan immediately with an optional
    # simulated "now" timestamp.
    async def force_scan(self, now: datetime | None = None) -> None:
        ref = now or datetime.now(UTC)
        async with self._lock:
            for state in list(self._sessions.values()):
                if state.closed:
                    continue
                if ref - state.last_activity_at >= self._heartbeat_timeout:
                    await self._emit_end(state, ref)
                    state.closed = True

    # ------------------------------------------------------------------
    # Boundary RPCs
    # ------------------------------------------------------------------

    async def _emit_start(
        self,
        state: SessionState,
        at: datetime,
        *,
        git_head: str = "",
        git_status: list[str] | None = None,
    ) -> None:
        if self._stub is None:
            return
        try:
            from ai_council_proto.ai_council.common.v1 import Timestamp  # noqa: PLC0415
            from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
                RecordSessionBoundaryRequest,
                SessionBoundaryKind,
            )

            request = RecordSessionBoundaryRequest(
                session_id=state.session_id,
                user_id=state.user_id or "",
                company_id=state.company_id or "",
                user_name=state.user_name or "",
                client_name=state.client_name,
                kind=SessionBoundaryKind.START,
                at=Timestamp(seconds=int(at.timestamp())),
                git_head=git_head or "",
                git_status=list(git_status or []),
                feature_flags=dict(state.feature_flags),
            )
            await asyncio.wait_for(
                self._stub.record_session_boundary(request),
                timeout=5.0,
            )
        except Exception:
            logger.warning(
                "failed to emit START boundary for session %s",
                state.session_id,
                exc_info=True,
            )

    async def _emit_end(self, state: SessionState, at: datetime) -> None:
        if self._stub is None:
            return
        try:
            from ai_council_proto.ai_council.common.v1 import Timestamp  # noqa: PLC0415
            from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
                RecordSessionBoundaryRequest,
                SessionBoundaryKind,
            )

            request = RecordSessionBoundaryRequest(
                session_id=state.session_id,
                user_id=state.user_id or "",
                client_name=state.client_name,
                kind=SessionBoundaryKind.END,
                at=Timestamp(seconds=int(at.timestamp())),
                feature_flags=dict(state.feature_flags),
            )
            await asyncio.wait_for(
                self._stub.record_session_boundary(request),
                timeout=5.0,
            )
        except Exception:
            logger.warning(
                "failed to emit END boundary for session %s",
                state.session_id,
                exc_info=True,
            )


__all__ = ["SessionBoundaryDetector", "SessionState"]
