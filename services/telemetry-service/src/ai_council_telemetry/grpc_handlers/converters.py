"""Proto <-> python conversions shared by the gRPC handlers.

Keeps all ``Timestamp``/``UUID``/enum coercion in one place so the
handlers stay focused on orchestration, not marshalling.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import (
    ClientHookEventType,
    McpToolCallEvent,
    SessionBoundaryKind,
)
from ai_council_proto.ai_council.telemetry.v1 import (
    SessionOutcome as ProtoSessionOutcome,
)
from ai_council_shared.hook_events import HookEvent
from ai_council_shared.mcp_config import RECORDED_SESSION_SOURCES, RUN_KINDS, recorded_mark

from ai_council_telemetry.clock import ClockSource


def ts_to_datetime(ts: Timestamp | None) -> datetime | None:
    """The CLIENT's timestamp, or ``None`` when the client sent none.

    Returning ``None`` rather than *now* is the whole point (AF-93). This used to
    substitute the server clock silently, so two different measurements — when the
    event happened and when we received it — shared one column with nothing on the row
    to tell them apart. Callers now decide out loud via :func:`resolve_event_time`,
    and the row records which clock it ended up with.
    """
    if ts is None or (ts.seconds == 0 and ts.nanos == 0):
        return None
    micros = ts.nanos // 1000
    return datetime.fromtimestamp(ts.seconds, tz=UTC).replace(microsecond=micros)


@dataclass(frozen=True)
class EventTime:
    """Both time axes of one ingested event, plus which one ``at`` came from.

    Kept as one object rather than three arguments because a caller that resolves the
    time here and stamps the source somewhere else will eventually stamp the wrong one
    — the same reason :class:`FollowupReport` carries its own denominator.
    """

    #: What goes in the event-time column (`started_at` / `occurred_at`).
    at: datetime
    #: When this service accepted the event, always by the server's clock.
    received_at: datetime
    #: Which clock ``at`` holds. See :mod:`ai_council_telemetry.clock`.
    source: ClockSource

    @property
    def lag_seconds(self) -> float | None:
        """How late the event arrived, or ``None`` when that is unknowable.

        Unknowable is not zero: for a receipt-timed row the two axes are the same
        instant by construction, so reporting 0 s would be a measurement of our own
        assignment. That is exactly what the lag histogram used to do for every hook
        event ever recorded.
        """
        if self.source is not ClockSource.CLIENT:
            return None
        return max(0.0, (self.received_at - self.at).total_seconds())


def resolve_event_time(ts: Timestamp | None) -> EventTime:
    """Decide which clock this event is stamped with, and say so.

    A missing client timestamp does NOT reject the event: hooks installed before they
    learned to send one are still real work, and a fire-and-forget client must not have
    its events refused for a field it does not know about. The receipt time is used
    instead and the row says it is a receipt time.
    """
    received_at = datetime.now(UTC)
    client_at = ts_to_datetime(ts)
    if client_at is None:
        return EventTime(
            at=received_at, received_at=received_at, source=ClockSource.RECEIPT,
        )
    return EventTime(at=client_at, received_at=received_at, source=ClockSource.CLIENT)


def datetime_to_ts(value: datetime | None) -> Timestamp:
    """Convert a ``datetime`` (assumed UTC if naive) to a proto ``Timestamp``."""
    if value is None:
        return Timestamp()
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    seconds = int(value.timestamp())
    nanos = value.microsecond * 1000
    return Timestamp(seconds=seconds, nanos=nanos)


def normalise_uuid(raw: str) -> str | None:
    """Validate a UUID string. Returns ``None`` for empty/invalid input.

    We accept the string form and store it in the UUID column via
    ``UUID(as_uuid=False)``. Invalid strings are dropped (not raised)
    because ingest is fire-and-forget and a malformed user_id should
    not fail the whole batch.
    """
    if not raw:
        return None
    try:
        return str(UUID(raw))
    except (ValueError, AttributeError):
        return None


_SESSION_BOUNDARY_KIND_MAP = {
    SessionBoundaryKind.START: "START",
    SessionBoundaryKind.HEARTBEAT: "HEARTBEAT",
    SessionBoundaryKind.END: "END",
}


def session_boundary_kind_to_str(kind: SessionBoundaryKind) -> str:
    """Map the proto enum to the repository's string contract."""
    mapped = _SESSION_BOUNDARY_KIND_MAP.get(kind)
    if mapped is None:
        raise ValueError(f"unspecified session boundary kind: {kind!r}")
    return mapped


#: Derived, not restated: the persisted string lives on `HookEvent` and nowhere else
#: (AF-26). A proto value the vocabulary has not declared is absent here, so the
#: lookup below refuses it — see `hook_events.py` for why refusing is the correct
#: direction and what the other seams used to do instead.
_CLIENT_HOOK_EVENT_TYPE_MAP = {event.proto: event.value for event in HookEvent}


def client_hook_event_type_to_str(event_type: ClientHookEventType) -> str:
    """Map the proto enum to the persisted ``event_type`` string."""
    mapped = _CLIENT_HOOK_EVENT_TYPE_MAP.get(event_type)
    if mapped is None:
        raise ValueError(f"unspecified client hook event type: {event_type!r}")
    return mapped


def _caller_marks(event: McpToolCallEvent) -> dict[str, str | None]:
    """Who ran the call and how it named its session, judged here, once, against the closed sets.

    A value outside a set is kept as `unknown` (the ingest handler says so in the log), and nothing
    declared — a producer that predates the fields — is stored as NULL, "not recorded".
    """
    return {
        "session_source": recorded_mark(event.session_source, RECORDED_SESSION_SOURCES) or None,
        "run_kind": recorded_mark(event.run_kind, RUN_KINDS) or None,
    }


def mcp_tool_call_to_row(event: McpToolCallEvent) -> dict[str, object]:
    """Convert a proto ``McpToolCallEvent`` to a repository-insertable dict.

    String → None coercions mirror the nullable columns on the model.

    The time axes are resolved here, once, so the three columns that describe them
    cannot be filled from different decisions on different code paths.
    """
    when = resolve_event_time(event.started_at)
    return {
        # Empty string, not None: the column is UUID and an empty key must arrive as
        # SQL NULL so it cannot collide with another unkeyed row in the unique index.
        "event_id": normalise_uuid(event.event_id),
        "session_id": event.session_id,
        "project_id": normalise_uuid(event.project_id),
        "user_id": normalise_uuid(event.user_id),
        # ADR-041 phase 7.4: tenant scope for the read path (MCP Live).
        "company_id": normalise_uuid(event.company_id),
        "tool_name": event.tool_name,
        "client_name": event.client_name or None,
        "client_version": event.client_version or None,
        "started_at": when.at,
        "received_at": when.received_at,
        "clock_source": when.source.value,
        "duration_ms": event.duration_ms,
        "success": event.success,
        "error_type": event.error_type or None,
        "request_size_bytes": event.request_size_bytes or None,
        "response_size_bytes": event.response_size_bytes or None,
        "estimated_input_tokens": event.estimated_input_tokens or None,
        "estimated_output_tokens": event.estimated_output_tokens or None,
        "args_hash": event.args_hash or None,
        "args_fingerprint": dict(event.args_fingerprint) if event.args_fingerprint else None,
        # `{}` / `[]` rather than None, and the difference is not cosmetic.
        # SQLAlchemy's JSONB writes Python None as JSON `null`, not SQL NULL, so
        # returning None here produced a fourth state that means nothing: neither
        # "never measured" (SQL NULL, on rows written before these columns existed)
        # nor "measured, delivered nothing". It also breaks any SQL over the column
        # — `jsonb_array_elements_text` on a JSON null errors with "cannot extract
        # elements from a scalar", which is how this was found.
        "result_fingerprint": dict(event.result_fingerprint or {}),
        "delivered_knowledge": list(event.delivered_knowledge or []),
        "feature_flags": dict(event.feature_flags) if event.feature_flags else None,
        "mcp_profile": event.mcp_profile or None,
        "active_modes": list(event.active_modes) if event.active_modes else None,
        **_caller_marks(event),
    }


# Written by every outcome write, masked or not: the row's identity, and when THIS write
# measured what it carries. A partial writer knows both about its own write.
_ALWAYS_WRITTEN = frozenset({"session_id", "measured_at"})


def session_outcome_to_row(
    outcome: ProtoSessionOutcome,
    write_fields: Sequence[str] = (),
) -> dict[str, object]:
    """Convert a proto ``SessionOutcome`` to a repository-insertable dict.

    ``write_fields`` names the fields the caller is WRITING; empty means all of them.
    Anything not named is left out of the returned dict entirely, so the upsert neither
    inserts nor updates that column.

    It exists because proto3 scalars have no presence. A caller sending only the rework
    fields also sends ``smells_after=0``, ``total_mcp_calls=0`` and every other default,
    and this converter cannot tell those from measurements — so without the mask the
    24-hour rework update overwrites the smell delta the evaluation stored the day before.
    The mask makes "I am writing these three columns" a statement rather than something the
    receiver has to infer from values that look identical either way.

    ``session_id`` and ``measured_at`` are always present: the first identifies the row and
    the second is when THIS write measured what it carries, which every writer knows about
    its own write.

    An unknown name is an error rather than a no-op — a typo would otherwise silently drop
    the one column the request existed to write.
    """
    violations_detail: dict | None = None
    if outcome.violations_detail_json:
        import json  # local import — only hit on the outcome path
        try:
            violations_detail = json.loads(outcome.violations_detail_json)
        except json.JSONDecodeError:
            violations_detail = {"_raw": outcome.violations_detail_json}

    row: dict[str, object] = {
        "session_id": outcome.session_id,
        "smells_before": outcome.smells_before,
        "smells_after": outcome.smells_after,
        "smells_introduced_fqns": list(outcome.smells_introduced_fqns) or None,
        "smells_resolved_fqns": list(outcome.smells_resolved_fqns) or None,
        "conventions_violated_must": outcome.conventions_violated_must,
        "conventions_violated_should": outcome.conventions_violated_should,
        "violations_detail": violations_detail,
        "knowledge_entries_created": outcome.knowledge_entries_created,
        "conventions_created": outcome.conventions_created,
        "files_touched_again_24h": list(outcome.files_touched_again_24_h) or None,
        # None when the producer could not compute it — the column is nullable precisely so
        # that "not measurable" is storable. Never coerce it to 0.0 on the way past.
        "rework_rate": outcome.rework_rate,
        "rework_denominator": outcome.rework_denominator,
        "total_mcp_calls": outcome.total_mcp_calls,
        "unique_tools_used": outcome.unique_tools_used,
        "pre_edit_check_performed": outcome.pre_edit_check_performed,
        "reflection_tools_used": outcome.reflection_tools_used,
        "reanalysis_duration_ms": outcome.reanalysis_duration_ms,
        # No second axis on this table, and it needs none: the only writer is our own
        # orchestrator workflow, so "when it was measured" and "when we stored it" are
        # the same clock either way. The fallback is spelled out rather than hidden in
        # the converter so that stays a statement instead of an accident.
        "measured_at": resolve_event_time(outcome.measured_at).at,
    }
    if not write_fields:
        return row

    unknown = sorted(set(write_fields) - set(row))
    if unknown:
        raise ValueError(
            "StoreSessionOutcomeRequest.write_fields names unknown SessionOutcome "
            f"field(s): {', '.join(unknown)}",
        )
    keep = set(write_fields) | _ALWAYS_WRITTEN
    return {k: v for k, v in row.items() if k in keep}
