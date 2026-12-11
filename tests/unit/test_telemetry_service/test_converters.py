"""Unit tests for proto <-> python converters used by telemetry handlers."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import (
    ClientHookEventType,
    McpToolCallEvent,
    SessionBoundaryKind,
)
from ai_council_telemetry.clock import ClockSource
from ai_council_telemetry.grpc_handlers.converters import (
    client_hook_event_type_to_str,
    datetime_to_ts,
    mcp_tool_call_to_row,
    normalise_uuid,
    resolve_event_time,
    session_boundary_kind_to_str,
    ts_to_datetime,
)


def test_ts_to_datetime_roundtrip() -> None:
    dt = datetime(2026, 4, 9, 12, 34, 56, 789000, tzinfo=UTC)
    ts = datetime_to_ts(dt)
    back = ts_to_datetime(ts)
    assert back == dt


def test_ts_to_datetime_reports_a_missing_client_stamp_as_missing() -> None:
    """No fabrication (AF-93): a zero timestamp is an absence, not "now".

    The old behaviour returned the server clock, so an event the client never timed
    became indistinguishable from one it did — which is how 40 011 hook rows came to
    hold a receipt time in a column read as the client's.
    """
    assert ts_to_datetime(Timestamp()) is None
    assert ts_to_datetime(None) is None


def test_resolve_event_time_uses_the_client_stamp_when_there_is_one() -> None:
    dt = datetime(2026, 4, 9, 12, 34, 56, 789000, tzinfo=UTC)
    before = datetime.now(UTC)
    when = resolve_event_time(datetime_to_ts(dt))
    after = datetime.now(UTC)

    assert when.at == dt
    assert when.source is ClockSource.CLIENT
    assert before <= when.received_at <= after
    # A stamp from 2026-04 arriving today is late by months, and that is reportable.
    assert when.lag_seconds is not None
    assert when.lag_seconds > 0


def test_resolve_event_time_falls_back_to_receipt_and_says_so() -> None:
    """The control case: no client stamp still stores the event, never claiming a lag.

    Reporting 0 s here would be the histogram measuring this function's own assignment
    — which is exactly what it did for every `client_hook_event` ever ingested.
    """
    when = resolve_event_time(Timestamp())

    assert when.source is ClockSource.RECEIPT
    assert when.at == when.received_at
    assert when.lag_seconds is None


def test_datetime_to_ts_handles_naive_datetime() -> None:
    naive = datetime(2026, 4, 9, 12, 0, 0)
    ts = datetime_to_ts(naive)
    assert ts.seconds == int(naive.replace(tzinfo=UTC).timestamp())


def test_normalise_uuid_accepts_valid() -> None:
    raw = "11111111-2222-3333-4444-555555555555"
    assert normalise_uuid(raw) == raw


def test_normalise_uuid_rejects_invalid() -> None:
    assert normalise_uuid("not-a-uuid") is None
    assert normalise_uuid("") is None


def test_session_boundary_kind_to_str_mapping() -> None:
    assert session_boundary_kind_to_str(SessionBoundaryKind.START) == "START"
    assert session_boundary_kind_to_str(SessionBoundaryKind.HEARTBEAT) == "HEARTBEAT"
    assert session_boundary_kind_to_str(SessionBoundaryKind.END) == "END"


def test_session_boundary_kind_unspecified_raises() -> None:
    with pytest.raises(ValueError, match="unspecified"):
        session_boundary_kind_to_str(SessionBoundaryKind.UNSPECIFIED)


def test_client_hook_event_type_mapping() -> None:
    assert client_hook_event_type_to_str(ClientHookEventType.FILE_READ) == "file_read"
    assert (
        client_hook_event_type_to_str(ClientHookEventType.USER_PROMPT_LENGTH)
        == "user_prompt_length"
    )


def test_mcp_tool_call_to_row_maps_all_fields() -> None:
    event = McpToolCallEvent(
        session_id="sess-1",
        project_id="11111111-2222-3333-4444-555555555555",
        user_id="66666666-7777-8888-9999-000000000000",
        company_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        tool_name="search_code",
        client_name="claude-code",
        client_version="1.0",
        started_at=Timestamp(seconds=1_000_000),
        duration_ms=42,
        success=True,
        args_fingerprint={"entity_type": "Class"},
        feature_flags={"enforcement": "on"},
        mcp_profile="dev",
        active_modes=["analyze"],
    )
    row = mcp_tool_call_to_row(event)
    assert row["session_id"] == "sess-1"
    assert row["tool_name"] == "search_code"
    assert row["project_id"] == "11111111-2222-3333-4444-555555555555"
    assert row["user_id"] == "66666666-7777-8888-9999-000000000000"
    # ADR-041 phase 7.4: tenant scope carried through for read-path filtering.
    assert row["company_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert row["duration_ms"] == 42
    assert row["success"] is True
    assert row["args_fingerprint"] == {"entity_type": "Class"}
    assert row["feature_flags"] == {"enforcement": "on"}
    assert row["mcp_profile"] == "dev"
    assert row["active_modes"] == ["analyze"]
    assert isinstance(row["started_at"], datetime)


@pytest.mark.parametrize(
    ("declared_source", "declared_kind", "stored_source", "stored_kind"),
    [
        # What spawners and the bridge declare, and the server's own stamp.
        ("spawner", "job", "spawner", "job"),
        ("hook", "interactive", "hook", "interactive"),
        ("absent", "", "absent", None),
        # Outside the closed sets: kept as `unknown`, so the call still says it was declared.
        ("bridge-v9", "nightly", "unknown", "unknown"),
        ("x" * 500, "y" * 500, "unknown", "unknown"),
        # A producer that predates the fields: NULL, "not recorded" — never a guessed kind.
        ("", "", None, None),
    ],
)
def test_the_caller_s_marks_are_stored_inside_their_closed_sets(
    declared_source: str, declared_kind: str, stored_source: str | None, stored_kind: str | None,
) -> None:
    """The columns are short (migration 024) and any local process can fill these headers: one
    oversized value must not fail the insert of the batch it rides in."""
    event = McpToolCallEvent(
        tool_name="tool",
        session_source=declared_source,
        run_kind=declared_kind,
    )
    row = mcp_tool_call_to_row(event)
    assert row["session_source"] == stored_source
    assert row["run_kind"] == stored_kind


def test_mcp_tool_call_to_row_empty_collections_become_none() -> None:
    event = McpToolCallEvent(
        session_id="sess-1",
        tool_name="tool",
        success=False,
    )
    row = mcp_tool_call_to_row(event)
    # Empty maps / repeated fields normalise to None
    assert row["args_fingerprint"] is None
    assert row["feature_flags"] is None
    assert row["active_modes"] is None
    # UUIDs default-empty become None (not ""), so PG UUID column accepts them
    assert row["project_id"] is None
    assert row["user_id"] is None
