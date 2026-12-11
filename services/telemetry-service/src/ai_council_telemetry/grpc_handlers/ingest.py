"""Ingest RPC handlers: ``RecordMcpToolCallBatch``, ``RecordSessionBoundary``,
``RecordClientHookEvent``.

Validation policy: validation runs here, **not** in the repository.
Each event that fails validation is counted in the response's
``rejected_count`` with a short reason — the batch is not aborted.
This keeps the ingest path fire-and-forget friendly: a single bad
event never drops a whole batch.
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

import grpclib
from ai_council_proto.ai_council.telemetry.v1 import (
    McpToolCallEvent,
    RecordClientHookEventRequest,
    RecordClientHookEventResponse,
    RecordMcpToolCallBatchRequest,
    RecordMcpToolCallBatchResponse,
    RecordSessionBoundaryRequest,
    RecordSessionBoundaryResponse,
)
from ai_council_shared.hook_events import HookEvent
from ai_council_shared.mcp_config import UNKNOWN_MARK

from ai_council_telemetry.clock import ClockSource
from ai_council_telemetry.grpc_handlers.converters import (
    EventTime,
    client_hook_event_type_to_str,
    mcp_tool_call_to_row,
    normalise_uuid,
    resolve_event_time,
    session_boundary_kind_to_str,
    ts_to_datetime,
)
from ai_council_telemetry.metrics import (
    db_query_duration_seconds,
    ingest_accepted_events_total,
    ingest_dropped_payload_keys_total,
    ingest_errors_total,
    ingest_lag_seconds,
    ingest_rejected_events_total,
    mark_successful_ingest,
)
from ai_council_telemetry.storage.repository import TelemetryRepository

logger = logging.getLogger(__name__)

# Hard cap per batch — mirrors the mcp-server's dispatcher flush size (50)
# with headroom. Oversized batches usually mean a buggy client.
_MAX_BATCH_SIZE = 10_000

# PII guard: payload keys allowed on client_hook_event per event_type. Derived from
# the vocabulary (AF-26) — this list used to be its own copy, and a type missing from
# it had its whole payload stripped while the row was still stored, so a registration
# bug reached the reader as the fact "this delivery carried no entries".
_ALLOWED_HOOK_PAYLOAD_KEYS: dict[str, frozenset[str]] = {
    event.value: event.payload_keys for event in HookEvent
}

#: Which producer a gap came from. One value today; stored rather than assumed so a
#: second producer never has to be told apart by guessing which one it must have been.
_GAP_SOURCE_MCP_DISPATCHER = "mcp_dispatcher"


#: How long one repeated client skew stays quiet after it has been reported once — an
#: (event_type, key-set) the payload guard dropped, or a declared value outside its closed
#: set. Five minutes: long enough that a client stuck one version behind writes twelve
#: lines an hour instead of one per Read, short enough that a NEW skew still shows up
#: while somebody is looking.
_SKEW_LOG_WINDOW_SECONDS = 300.0

#: Last time each (subject, items) skew was logged, on the monotonic clock. Bounded by
#: the vocabulary times what a client can invent; a client inventing without end would
#: grow it, which is why the entries expire.
_skew_last_logged: dict[tuple[str, frozenset[str]], float] = {}


def _should_log_skew(subject: str, items: set[str]) -> bool:
    """True the first time this exact skew is seen, then once per window (AF-113)."""
    now = time.monotonic()
    key = (subject, frozenset(items))
    last = _skew_last_logged.get(key)
    if last is not None and now - last < _SKEW_LOG_WINDOW_SECONDS:
        return False
    # Expire while we are here, so a client inventing values cannot grow this
    # without bound just by never repeating itself.
    for stale, seen_at in list(_skew_last_logged.items()):
        if now - seen_at >= _SKEW_LOG_WINDOW_SECONDS:
            del _skew_last_logged[stale]
    _skew_last_logged[key] = now
    return True


def _log_unknown_marks(event: object, row: dict[str, object]) -> None:
    """Say which declared caller mark the converter could not place in its closed set.

    The row keeps ``unknown`` so the call still counts; the log names what was actually
    sent (clipped — any local process can put anything in a header), once per window.
    """
    for column in ("session_source", "run_kind"):
        if row.get(column) != UNKNOWN_MARK:
            continue
        declared = str(getattr(event, column, ""))[:64]
        if _should_log_skew(f"mcp_tool_call.{column}", {declared}):
            logger.warning(
                "mcp_tool_call declared %s=%r, outside its closed set; recorded as %r "
                "(the same value is not logged again for %ds)",
                column,
                declared,
                UNKNOWN_MARK,
                int(_SKEW_LOG_WINDOW_SECONDS),
            )


def _record_lag(when: EventTime, kind: str) -> None:
    """Observe ingest lag — but only where a lag was actually measured (AF-93).

    A receipt-timed event has no lag to report: both axes are the same instant because
    this service assigned them. Observing 0 s there is not a cheap approximation, it is
    the histogram measuring its own bookkeeping, and it is what the metric did for
    every `client_hook_event` ever ingested — 0.48 s mean on the live stand, which was
    the gateway truncating to whole seconds and nothing else.
    """
    lag = when.lag_seconds
    if lag is None:
        return
    ingest_lag_seconds.labels(kind=kind).observe(lag)


def _accepted_tool_call_row(event: McpToolCallEvent) -> dict[str, object]:
    """The row an accepted call is stored as, with what accepting it reports on the way: a caller
    mark outside its closed set (log) and the lag between the call and its receipt (metric)."""
    row = mcp_tool_call_to_row(event)
    _log_unknown_marks(event, row)
    _record_lag(
        EventTime(
            at=row["started_at"],  # type: ignore[arg-type]
            received_at=row["received_at"],  # type: ignore[arg-type]
            source=ClockSource(row["clock_source"]),
        ),
        "mcp_tool_call",
    )
    return row


class IngestHandler:
    """Handles the three ingest RPCs."""

    def __init__(self, repository: TelemetryRepository) -> None:
        self._repository = repository

    # ------------------------------------------------------------------
    # RecordMcpToolCallBatch
    # ------------------------------------------------------------------

    async def record_mcp_tool_call_batch(
        self,
        request: RecordMcpToolCallBatchRequest,
    ) -> RecordMcpToolCallBatchResponse:
        # Gaps first, and before the empty-batch shortcut: a producer shutting down
        # with nothing left to send still has to get its report out, and that arrives
        # here as a request with no events at all (AF-94).
        await self._record_gaps(request.gaps)

        if not request.events:
            return RecordMcpToolCallBatchResponse(
                accepted_count=0,
                rejected_count=0,
                rejection_reasons=[],
            )

        if len(request.events) > _MAX_BATCH_SIZE:
            raise grpclib.GRPCError(
                grpclib.const.Status.RESOURCE_EXHAUSTED,
                f"batch too large: {len(request.events)} > {_MAX_BATCH_SIZE}",
            )

        valid_rows: list[dict[str, object]] = []
        rejected_count = 0
        reasons: list[str] = []

        for event in request.events:
            error = self._validate_tool_call(event)
            if error is not None:
                rejected_count += 1
                reasons.append(error)
                ingest_rejected_events_total.labels(
                    kind="mcp_tool_call",
                    reason=error,
                ).inc()
                continue
            valid_rows.append(_accepted_tool_call_row(event))

        if valid_rows:
            start = time.perf_counter()
            try:
                await self._repository.insert_mcp_tool_calls_batch(valid_rows)
            except Exception:  # noqa: BLE001 — top-level ingest guard
                ingest_errors_total.labels(operation="insert_mcp_tool_calls").inc()
                logger.exception(
                    "Failed to insert mcp_tool_call batch of %d rows",
                    len(valid_rows),
                )
                raise
            finally:
                db_query_duration_seconds.labels(
                    operation="insert_mcp_tool_calls",
                ).observe(time.perf_counter() - start)
            mark_successful_ingest()
            ingest_accepted_events_total.labels(kind="mcp_tool_call").inc(
                len(valid_rows),
            )

        return RecordMcpToolCallBatchResponse(
            accepted_count=len(valid_rows),
            rejected_count=rejected_count,
            rejection_reasons=reasons[:10],  # cap to keep the response small
        )

    async def _record_gaps(self, gaps: list[Any]) -> None:
        """Persist what the producer reported losing, or fail the whole call.

        Failing is the point. A producer clears its gap only when this RPC succeeds,
        so swallowing the error here would let the one record of a real loss disappear
        while the producer believed it had been handed over — which is the shape of
        the defect this whole change exists to remove, reproduced one layer down.
        """
        if not gaps:
            return
        received_at = datetime.now(UTC)
        rows = [
            {
                "reported_at": received_at,
                "source": _GAP_SOURCE_MCP_DISPATCHER,
                "reason": gap.reason or "unknown",
                "event_count": int(gap.event_count or 0),
                "first_at": ts_to_datetime(gap.first_at),
                "last_at": ts_to_datetime(gap.last_at),
                "company_id": normalise_uuid(gap.company_id),
            }
            for gap in gaps
            if int(gap.event_count or 0) > 0
        ]
        if not rows:
            return
        try:
            await self._repository.record_ingest_gaps(rows)
        except Exception:
            ingest_errors_total.labels(operation="record_ingest_gaps").inc()
            logger.exception("Failed to persist %d ingest gap(s)", len(rows))
            raise

    @staticmethod
    def _validate_tool_call(event: object) -> str | None:
        """Return a rejection reason or ``None`` if the event is valid.

        A missing ``session_id`` is deliberately NOT a rejection. Which session a
        call belongs to is a fact ABOUT THE SESSION; what tool ran, how long it
        took and whether it failed are facts about the CALL, and they stay true
        when nobody named the run. MCP protocol revision 2026-07-28 made every
        request self-contained (no handshake, no ``Mcp-Session-Id``), so an
        unnamed call is now an ordinary occurrence rather than a malformed event.

        Refusing to store it costs twice: the tool statistics lose real calls,
        and the share of unattributed work — the one number that would have made
        the August 2026 outage visible on the day it started instead of a week
        later — becomes unmeasurable, because you cannot count what you declined
        to write. Session-scoped events (``record_session_boundary``,
        ``record_client_hook_event``) still require it; there they are the subject.
        """
        if not getattr(event, "tool_name", None):
            return "missing_tool_name"
        return None

    # ------------------------------------------------------------------
    # RecordSessionBoundary
    # ------------------------------------------------------------------

    async def record_session_boundary(
        self,
        request: RecordSessionBoundaryRequest,
    ) -> RecordSessionBoundaryResponse:
        if not request.session_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "session_id is required",
            )

        try:
            kind_str = session_boundary_kind_to_str(request.kind)
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                str(exc),
            ) from exc

        when = resolve_event_time(request.at)
        _record_lag(when, "session_boundary")

        start = time.perf_counter()
        try:
            await self._repository.upsert_session_boundary(
                session_id=request.session_id,
                kind=kind_str,
                at=when.at,
                project_id=normalise_uuid(request.project_id),
                user_id=normalise_uuid(request.user_id),
                company_id=normalise_uuid(request.company_id),
                user_name=request.user_name or None,
                client_name=request.client_name or None,
                git_head=request.git_head or None,
                git_status=list(request.git_status) if request.git_status else None,
                feature_flags=(
                    dict(request.feature_flags) if request.feature_flags else None
                ),
            )
        except Exception:  # noqa: BLE001
            ingest_errors_total.labels(operation="upsert_session_boundary").inc()
            logger.exception(
                "Failed to upsert session boundary: session_id=%s kind=%s",
                request.session_id,
                kind_str,
            )
            raise
        finally:
            db_query_duration_seconds.labels(
                operation="upsert_session_boundary",
            ).observe(time.perf_counter() - start)

        mark_successful_ingest()
        ingest_accepted_events_total.labels(kind="session_boundary").inc()
        return RecordSessionBoundaryResponse()

    # ------------------------------------------------------------------
    # RecordClientHookEvent
    # ------------------------------------------------------------------

    async def record_client_hook_event(
        self,
        request: RecordClientHookEventRequest,
    ) -> RecordClientHookEventResponse:
        if not request.session_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "session_id is required",
            )

        try:
            event_type = client_hook_event_type_to_str(request.event_type)
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                str(exc),
            ) from exc

        payload = dict(request.payload) if request.payload else {}
        filtered_payload = self._filter_hook_payload(event_type, payload)
        when = resolve_event_time(request.occurred_at)
        event_time = when.at
        _record_lag(when, "client_hook_event")

        start = time.perf_counter()
        try:
            await self._repository.insert_client_hook_event(
                session_id=request.session_id,
                event_type=event_type,
                occurred_at=event_time,
                received_at=when.received_at,
                clock_source=when.source.value,
                user_id=normalise_uuid(request.user_id),
                company_id=normalise_uuid(request.company_id),
                # Not stored on the event row — passed so the session it belongs
                # to can be filled in if it was born before we sent identity.
                user_name=request.user_name or None,
                payload=filtered_payload or None,
            )
        except Exception:  # noqa: BLE001
            ingest_errors_total.labels(operation="insert_client_hook_event").inc()
            logger.exception(
                "Failed to insert client_hook_event: session_id=%s type=%s",
                request.session_id,
                event_type,
            )
            raise
        finally:
            db_query_duration_seconds.labels(
                operation="insert_client_hook_event",
            ).observe(time.perf_counter() - start)

        # Translate SessionStart into an agent_session START boundary.
        # The client hook is the authoritative source of session identity:
        # it carries Claude Code's stable conversation session_id — the SAME
        # id present on file_read / file_edit events — whereas the mcp-server
        # boundary detector only ever sees the server-assigned MCP-protocol
        # session id. Keying agent_session by the Claude id here is what makes
        # file-edit derivation, close_sessions_by_root_id, and the outcome
        # find-query actually match the recorded edits. Without it the outcome
        # pipeline finds sessions with zero edited_files and skips every one.
        # Failure is logged but does NOT roll back the persisted hook event.
        if event_type == HookEvent.SESSION_START:
            try:
                await self._repository.upsert_session_boundary(
                    session_id=request.session_id,
                    kind="START",
                    at=event_time,
                    project_id=normalise_uuid(
                        filtered_payload.get("project_id") or "",
                    ),
                    user_id=normalise_uuid(request.user_id),
                    # Denormalised here because this IS the session's birth: the
                    # boundary detector never sees an interactive client (it only
                    # sees MCP-protocol sessions), so nothing later fills these
                    # in. Left unset, the sessions list had a user_id it could
                    # not render and fell back to the client name, and the row
                    # sat outside every company-scoped read path (ADR-041).
                    user_name=request.user_name or None,
                    company_id=normalise_uuid(request.company_id),
                    client_name=_hook_client(filtered_payload),
                    git_head=filtered_payload.get("git_head"),
                )
            except Exception:  # noqa: BLE001
                ingest_errors_total.labels(
                    operation="hook_session_start_boundary",
                ).inc()
                logger.exception(
                    "Failed to upsert START boundary on SessionStart hook: "
                    "session=%s",
                    request.session_id,
                )

        # Translate SessionEnd into an actual session-boundary close.
        # The hook only writes a metadata event; without this step the
        # `agent_session` row never gets `ended_at` set and shows up
        # forever in the live dashboard. Closes any `-resumed-N`
        # derivatives created by the boundary detector for the same
        # root session_id. Failure is logged but does NOT roll back the
        # already-persisted hook event.
        if event_type == HookEvent.SESSION_END:
            try:
                closed = await self._repository.close_sessions_by_root_id(
                    root_session_id=request.session_id,
                    at=event_time,
                )
                if closed:
                    logger.info(
                        "Closed %d agent_session row(s) on SessionEnd hook for root=%s",
                        closed, request.session_id,
                    )
            except Exception:  # noqa: BLE001
                ingest_errors_total.labels(operation="close_sessions_by_root_id").inc()
                logger.exception(
                    "Failed to close agent_session on SessionEnd hook: root=%s",
                    request.session_id,
                )

        mark_successful_ingest()
        ingest_accepted_events_total.labels(kind="client_hook_event").inc()
        return RecordClientHookEventResponse()

    @staticmethod
    def _filter_hook_payload(
        event_type: str,
        payload: dict[str, str],
    ) -> dict[str, str]:
        """Drop payload keys not whitelisted for this ``event_type``.

        This is the PII guard described in roadmap §2.1.2: unknown keys are stripped
        so a mis-configured client cannot leak prompt text or diff content. Dropping
        rather than refusing is deliberate on THIS side of the trust boundary — a
        client must not be able to fail an ingest. Our own writers get the opposite
        treatment (``models.py``: an unallowlisted key raises), because there it is a
        bug and not input.

        The warning is deduplicated per ``(event_type, keys)`` over
        :data:`_SKEW_LOG_WINDOW_SECONDS` (AF-113). A client one version behind
        sends the same extra key on EVERY Read, and the docstring here used to promise
        a "one-shot warning" that no code ever implemented — so the guard printed a
        line per event forever. That is not a tidiness question: a log nobody can read
        is a log nobody reads, which is exactly how `debug` hid an unfixed enum map in
        AM-2.3.c. The COUNT still grows on every event, in
        ``ingest_dropped_payload_keys_total`` — the deduplication drops repetition,
        not evidence.

        An event type with no allowlist entry is a REGISTRATION bug, and it is said
        out loud rather than expressed as "no keys allowed": stripping a whole
        payload silently is how a misconfiguration reaches the reader as a fact
        about the project (the AM-1.6.b inversion). The vocabulary gate makes this
        branch unreachable; it is here because "unreachable" is a property of the
        gate, not of this function.
        """
        allowed = _ALLOWED_HOOK_PAYLOAD_KEYS.get(event_type)
        if allowed is None:
            logger.error(
                "client_hook_event type %r has no payload allowlist — every key is "
                "being dropped and the row will be stored empty. Declare it in "
                "ai_council_shared.hook_events.HookEvent.",
                event_type,
            )
            allowed = frozenset()
        filtered = {k: v for k, v in payload.items() if k in allowed}
        dropped = set(payload) - set(filtered)
        if dropped:
            ingest_dropped_payload_keys_total.labels(event_type=event_type).inc(
                len(dropped),
            )
            if _should_log_skew(event_type, dropped):
                logger.warning(
                    "Dropped %d unknown client_hook_event payload keys: type=%s "
                    "keys=%s (further identical drops are counted in "
                    "ai_council_telemetry_ingest_dropped_payload_keys_total, not "
                    "logged, for %ds)",
                    len(dropped),
                    event_type,
                    sorted(dropped),
                    int(_SKEW_LOG_WINDOW_SECONDS),
                )
        return filtered


def _hook_client(payload: dict[str, str]) -> str:
    """The client a hook-born session is recorded under: the agent the hook program names.

    A program older than the ``agent`` key names none; its sessions keep ``claude-code``, the name
    every hook-born session was given before the program ran under other agents (HK-7.43).
    """
    return payload.get("agent") or "claude-code"
