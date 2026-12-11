"""Unit tests for :class:`SessionBoundaryDetector`.

Verifies START emission on first event, last_activity update on subsequent
events, forced heartbeat scan, resume semantics, and clean shutdown.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mcp_server.telemetry.session import SessionBoundaryDetector


@dataclass
class FakeStub:
    boundaries: list[Any] = field(default_factory=list)

    async def record_session_boundary(self, request: Any) -> Any:  # noqa: ANN401
        self.boundaries.append(request)
        return _Resp()


class _Resp:
    pass


def _event(session_id: str, user_id: str = "", company_id: str = "") -> Any:
    from ai_council_proto.ai_council.telemetry.v1 import McpToolCallEvent

    return McpToolCallEvent(
        session_id=session_id, user_id=user_id, company_id=company_id,
        client_name="ai-council-mcp", tool_name="search_code",
    )


async def test_first_event_emits_start_boundary():
    stub = FakeStub()
    detector = SessionBoundaryDetector(stub, heartbeat_timeout=timedelta(minutes=30))  # type: ignore[arg-type]
    resolved = await detector.handle_event(_event("sess-1"))
    assert resolved == "sess-1"
    from ai_council_proto.ai_council.telemetry.v1 import SessionBoundaryKind
    assert len(stub.boundaries) == 1
    assert stub.boundaries[0].kind == SessionBoundaryKind.START
    assert stub.boundaries[0].session_id == "sess-1"


async def test_start_boundary_carries_company_id():
    # ADR-041 phase 7.4: the agent_session START boundary is tenant-attributed.
    stub = FakeStub()
    detector = SessionBoundaryDetector(stub)  # type: ignore[arg-type]
    await detector.handle_event(_event("sess-1", company_id="co-9"))
    assert stub.boundaries[0].company_id == "co-9"


async def test_second_event_updates_last_activity_no_new_start():
    stub = FakeStub()
    detector = SessionBoundaryDetector(stub)  # type: ignore[arg-type]
    await detector.handle_event(_event("sess-1"))
    first_activity = detector.sessions["sess-1"].last_activity_at
    await detector.handle_event(_event("sess-1"))
    assert len(stub.boundaries) == 1  # still only START
    assert detector.sessions["sess-1"].last_activity_at >= first_activity
    assert detector.sessions["sess-1"].call_count == 2


async def test_forced_scan_emits_end_after_timeout():
    stub = FakeStub()
    detector = SessionBoundaryDetector(
        stub,  # type: ignore[arg-type]
        heartbeat_timeout=timedelta(seconds=1),
    )
    await detector.handle_event(_event("sess-1"))
    # Force scan with a "now" well after the timeout.
    future = datetime.now(UTC) + timedelta(minutes=5)
    await detector.force_scan(now=future)

    from ai_council_proto.ai_council.telemetry.v1 import SessionBoundaryKind
    kinds = [b.kind for b in stub.boundaries]
    assert SessionBoundaryKind.END in kinds
    assert detector.sessions["sess-1"].closed is True


async def test_resume_closed_session_remaps_to_resumed_id():
    stub = FakeStub()
    detector = SessionBoundaryDetector(
        stub,  # type: ignore[arg-type]
        heartbeat_timeout=timedelta(seconds=1),
    )
    await detector.handle_event(_event("sess-1"))
    await detector.force_scan(now=datetime.now(UTC) + timedelta(minutes=5))
    # Now re-send with the same session_id.
    resolved = await detector.handle_event(_event("sess-1"))
    assert resolved == "sess-1-resumed-1"
    assert "sess-1-resumed-1" in detector.sessions

    from ai_council_proto.ai_council.telemetry.v1 import SessionBoundaryKind
    starts = [
        b for b in stub.boundaries if b.kind == SessionBoundaryKind.START
    ]
    assert any(b.session_id == "sess-1-resumed-1" for b in starts)


async def test_a_resumed_session_keeps_receiving_calls_instead_of_forking():
    """The whole point of a session is that consecutive work shares one.

    The caller never learns about the ``-resumed-N`` remap — it keeps sending
    the ROOT id — so every later call finds the root state still closed. Each
    one then minted its own session: on the dev stand a single anonymous id had
    forked 610 times, every "session" holding exactly one tool call, and the
    MCP Live list was nothing but that (observed 2026-08-18).
    """
    stub = FakeStub()
    detector = SessionBoundaryDetector(
        stub,  # type: ignore[arg-type]
        heartbeat_timeout=timedelta(seconds=1),
    )
    await detector.handle_event(_event("sess-1"))
    await detector.force_scan(now=datetime.now(UTC) + timedelta(minutes=5))

    first = await detector.handle_event(_event("sess-1"))
    second = await detector.handle_event(_event("sess-1"))
    third = await detector.handle_event(_event("sess-1"))

    assert first == "sess-1-resumed-1"
    assert second == first, "the second call belongs to the resumed session"
    assert third == first
    assert detector.sessions[first].call_count == 3

    from ai_council_proto.ai_council.telemetry.v1 import SessionBoundaryKind
    starts = [b for b in stub.boundaries if b.kind == SessionBoundaryKind.START]
    assert [b.session_id for b in starts] == ["sess-1", "sess-1-resumed-1"], (
        "one START per real session, not one per call"
    )


async def test_a_second_real_gap_does_open_a_second_resumed_session():
    """The counter is not disabled — it counts GAPS, which is what it always
    meant. A pause long enough to close the resumed session opens the next."""
    stub = FakeStub()
    detector = SessionBoundaryDetector(
        stub,  # type: ignore[arg-type]
        heartbeat_timeout=timedelta(seconds=1),
    )
    await detector.handle_event(_event("sess-1"))
    await detector.force_scan(now=datetime.now(UTC) + timedelta(minutes=5))
    assert await detector.handle_event(_event("sess-1")) == "sess-1-resumed-1"

    # A second idle period closes the resumed session too.
    await detector.force_scan(now=datetime.now(UTC) + timedelta(minutes=10))
    assert await detector.handle_event(_event("sess-1")) == "sess-1-resumed-2"


async def test_stop_emits_end_for_open_sessions():
    stub = FakeStub()
    detector = SessionBoundaryDetector(stub)  # type: ignore[arg-type]
    await detector.handle_event(_event("sess-1"))
    await detector.handle_event(_event("sess-2"))
    await detector.stop()

    from ai_council_proto.ai_council.telemetry.v1 import SessionBoundaryKind
    end_ids = {
        b.session_id for b in stub.boundaries if b.kind == SessionBoundaryKind.END
    }
    assert end_ids == {"sess-1", "sess-2"}
