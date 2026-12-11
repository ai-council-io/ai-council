"""Unit tests for :class:`IngestHandler` using a fake repository.

These exercise the validation + PII-filter logic without spinning up a
real database. The full write path is covered by an integration test
that uses testcontainers PostgreSQL.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import (
    ClientHookEventType,
    McpToolCallEvent,
    RecordClientHookEventRequest,
    RecordMcpToolCallBatchRequest,
    RecordSessionBoundaryRequest,
    SessionBoundaryKind,
)
from ai_council_telemetry.grpc_handlers.ingest import IngestHandler


class FakeRepository:
    """In-memory double for :class:`TelemetryRepository`."""

    def __init__(self) -> None:
        self.tool_call_batches: list[list[dict[str, Any]]] = []
        self.session_boundaries: list[dict[str, Any]] = []
        self.hook_events: list[dict[str, Any]] = []
        self.close_calls: list[dict[str, Any]] = []
        self.close_return: int = 0
        self.ingest_gaps: list[dict[str, Any]] = []
        self.gaps_raise: bool = False

    async def insert_mcp_tool_calls_batch(
        self,
        events: Iterable[dict[str, Any]],
    ) -> int:
        rows = list(events)
        self.tool_call_batches.append(rows)
        return len(rows)

    async def upsert_session_boundary(self, **kwargs: Any) -> None:
        self.session_boundaries.append(kwargs)

    async def insert_client_hook_event(self, **kwargs: Any) -> None:
        self.hook_events.append(kwargs)

    async def record_ingest_gaps(self, gaps: Any) -> int:  # noqa: ANN401
        rows = list(gaps)
        if self.gaps_raise:
            raise RuntimeError("simulated gap write failure")
        self.ingest_gaps += rows
        return len(rows)

    async def close_sessions_by_root_id(self, **kwargs: Any) -> int:
        self.close_calls.append(kwargs)
        return self.close_return


def _valid_event(**overrides: Any) -> McpToolCallEvent:
    defaults: dict[str, Any] = {
        "session_id": "sess-1",
        "tool_name": "search_code",
        "success": True,
        "started_at": Timestamp(seconds=1_000_000),
        "duration_ms": 10,
    }
    defaults.update(overrides)
    return McpToolCallEvent(**defaults)


@pytest.mark.asyncio
async def test_record_mcp_tool_call_batch_accepts_valid_events() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordMcpToolCallBatchRequest(events=[_valid_event(), _valid_event()])
    response = await handler.record_mcp_tool_call_batch(request)

    assert response.accepted_count == 2
    assert response.rejected_count == 0
    assert len(repo.tool_call_batches) == 1
    assert len(repo.tool_call_batches[0]) == 2


@pytest.mark.asyncio
async def test_record_mcp_tool_call_batch_rejects_invalid_but_keeps_valid() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    bad_no_tool = _valid_event(tool_name="")
    good = _valid_event()

    request = RecordMcpToolCallBatchRequest(events=[good, bad_no_tool])
    response = await handler.record_mcp_tool_call_batch(request)

    assert response.accepted_count == 1
    assert response.rejected_count == 1
    assert "missing_tool_name" in response.rejection_reasons
    assert repo.tool_call_batches[0][0]["session_id"] == "sess-1"


@pytest.mark.asyncio
async def test_an_unattributed_call_is_stored_not_rejected() -> None:
    """No session named the run, so the row carries none — and is still stored.

    This used to be a rejection, which was invisible while the resolver invented
    an ``anonymous-<process>`` id for every unnamed call: the fake id passed
    validation, so nothing was ever dropped. Take the invention away — as
    protocol 2026-07-28 forces, having removed transport sessions — and the same
    rule silently deletes real calls instead.

    What must survive is the call itself: the tool ran, and the count of calls
    nobody claimed is the measure that makes a broken spawner visible.
    """
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    response = await handler.record_mcp_tool_call_batch(
        RecordMcpToolCallBatchRequest(events=[_valid_event(session_id="")]),
    )

    assert response.accepted_count == 1
    assert response.rejected_count == 0
    assert "missing_session_id" not in response.rejection_reasons
    # Empty, not substituted: "" is how the reader tells unattributed apart from
    # a session, and any placeholder here would merge unrelated clients into one.
    assert repo.tool_call_batches[0][0]["session_id"] == ""


@pytest.mark.asyncio
async def test_empty_batch_is_noop() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    response = await handler.record_mcp_tool_call_batch(
        RecordMcpToolCallBatchRequest(events=[]),
    )
    assert response.accepted_count == 0
    assert response.rejected_count == 0
    assert repo.tool_call_batches == []


@pytest.mark.asyncio
async def test_record_session_boundary_propagates_fields() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordSessionBoundaryRequest(
        session_id="sess-1",
        user_id="11111111-2222-3333-4444-555555555555",
        client_name="claude-code",
        kind=SessionBoundaryKind.START,
        at=Timestamp(seconds=1_000_000),
        git_head="abc123",
        git_status=["M file1.py"],
    )
    response = await handler.record_session_boundary(request)
    assert response is not None

    assert len(repo.session_boundaries) == 1
    recorded = repo.session_boundaries[0]
    assert recorded["session_id"] == "sess-1"
    assert recorded["kind"] == "START"
    assert recorded["client_name"] == "claude-code"
    assert recorded["user_id"] == "11111111-2222-3333-4444-555555555555"
    assert recorded["git_head"] == "abc123"
    assert recorded["git_status"] == ["M file1.py"]
    assert isinstance(recorded["at"], datetime)


@pytest.mark.asyncio
async def test_record_session_boundary_rejects_missing_session_id() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordSessionBoundaryRequest(
        session_id="",
        kind=SessionBoundaryKind.START,
    )
    with pytest.raises(grpclib.GRPCError) as excinfo:
        await handler.record_session_boundary(request)
    assert excinfo.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_record_session_boundary_rejects_unspecified_kind() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordSessionBoundaryRequest(
        session_id="sess-1",
        kind=SessionBoundaryKind.UNSPECIFIED,
    )
    with pytest.raises(grpclib.GRPCError) as excinfo:
        await handler.record_session_boundary(request)
    assert excinfo.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_client_hook_event_filters_non_whitelisted_payload_keys() -> None:
    """PII guard: unknown payload keys must be dropped."""
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="sess-1",
        event_type=ClientHookEventType.FILE_READ,
        occurred_at=Timestamp(seconds=1_000_000),
        payload={
            "file_path": "src/foo.py",
            "file_content": "leaked secret",  # must be dropped
            "user_prompt": "do evil",  # must be dropped
        },
    )
    await handler.record_client_hook_event(request)

    assert len(repo.hook_events) == 1
    event = repo.hook_events[0]
    assert event["event_type"] == "file_read"
    assert event["payload"] == {"file_path": "src/foo.py"}


@pytest.mark.asyncio
async def test_client_hook_event_user_prompt_allows_byte_count_only() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="sess-1",
        event_type=ClientHookEventType.USER_PROMPT_LENGTH,
        occurred_at=Timestamp(seconds=1_000_000),
        payload={"byte_count": "256", "text": "never should be here"},
    )
    await handler.record_client_hook_event(request)

    event = repo.hook_events[0]
    assert event["payload"] == {"byte_count": "256"}


@pytest.mark.asyncio
async def test_session_end_hook_triggers_session_close_by_root_id() -> None:
    """Receiving a SessionEnd hook closes sessions for the same root id."""
    repo = FakeRepository()
    repo.close_return = 2  # pretend root + one resumed got closed
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="root-abc",
        event_type=ClientHookEventType.SESSION_END,
        occurred_at=Timestamp(seconds=1_000_500),
        payload={"git_head": "abcdef0"},
    )
    await handler.record_client_hook_event(request)

    # Hook event is still recorded.
    assert len(repo.hook_events) == 1
    assert repo.hook_events[0]["event_type"] == "session_end"
    # AND the boundary close was triggered for the SAME root id.
    assert len(repo.close_calls) == 1
    assert repo.close_calls[0]["root_session_id"] == "root-abc"


@pytest.mark.asyncio
async def test_non_end_hooks_do_not_trigger_session_close() -> None:
    """SessionStart / file_read / etc must NOT close sessions."""
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    for event_type in (
        ClientHookEventType.SESSION_START,
        ClientHookEventType.FILE_READ,
        ClientHookEventType.FILE_EDIT,
        ClientHookEventType.USER_PROMPT_LENGTH,
    ):
        await handler.record_client_hook_event(
            RecordClientHookEventRequest(
                session_id="root-abc",
                event_type=event_type,
                occurred_at=Timestamp(seconds=1_000_500),
            ),
        )

    assert repo.close_calls == []


@pytest.mark.asyncio
async def test_session_end_hook_swallows_close_failure() -> None:
    """Hook event is persisted even if the boundary close raises."""
    class FlakyRepo(FakeRepository):
        async def close_sessions_by_root_id(self, **_kwargs: Any) -> int:
            raise RuntimeError("DB hiccup")

    repo = FlakyRepo()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="root-abc",
        event_type=ClientHookEventType.SESSION_END,
        occurred_at=Timestamp(seconds=1_000_500),
    )
    # Should not propagate — the hook event itself succeeded.
    await handler.record_client_hook_event(request)
    assert len(repo.hook_events) == 1


@pytest.mark.asyncio
async def test_session_start_hook_creates_agent_session_boundary() -> None:
    """SessionStart hook must create the agent_session keyed by Claude's
    conversation session_id.

    The client hook is the authoritative source of session identity — it
    carries the same session_id present on file_edit events. Without this
    boundary the file-edit JOIN never matches and the outcome pipeline
    computes nothing (it found 50 sessions and skipped all 50 in prod).
    """
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="claude-conv-123",
        user_id="11111111-2222-3333-4444-555555555555",
        event_type=ClientHookEventType.SESSION_START,
        occurred_at=Timestamp(seconds=1_000_000),
        payload={
            "git_head": "abc1234",
            "project_id": "99999999-8888-7777-6666-555555555555",
        },
    )
    await handler.record_client_hook_event(request)

    # Hook event is still recorded, and project_id survives the PII filter
    # (whitelisted for session_start).
    assert len(repo.hook_events) == 1
    assert repo.hook_events[0]["event_type"] == "session_start"
    assert repo.hook_events[0]["payload"] == {
        "git_head": "abc1234",
        "project_id": "99999999-8888-7777-6666-555555555555",
    }
    # AND a START boundary was upserted, keyed by the Claude session_id.
    assert len(repo.session_boundaries) == 1
    boundary = repo.session_boundaries[0]
    assert boundary["session_id"] == "claude-conv-123"
    assert boundary["kind"] == "START"
    assert boundary["client_name"] == "claude-code"
    assert boundary["user_id"] == "11111111-2222-3333-4444-555555555555"
    assert boundary["git_head"] == "abc1234"
    # project_id from the hook payload is attached so the outcome workflow
    # can reanalyse the right project and compute a real smell delta.
    assert boundary["project_id"] == "99999999-8888-7777-6666-555555555555"
    # A start is not a close.
    assert repo.close_calls == []


@pytest.mark.asyncio
async def test_session_start_names_the_agent_whose_hook_started_it() -> None:
    """The hook program runs under a dozen agents and names the one it runs under (``agent``).

    Recording every hook-born session as ``claude-code`` read a Codex session, whose MCP calls the
    bridge now carries under the hook's own session id (HK-7.43), as a Claude Code one on MCP Live.
    """
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    await handler.record_client_hook_event(
        RecordClientHookEventRequest(
            session_id="codex-thread-1",
            user_id="11111111-2222-3333-4444-555555555555",
            event_type=ClientHookEventType.SESSION_START,
            occurred_at=Timestamp(seconds=1_000_000),
            payload={"git_head": "abc1234", "agent": "codex"},
        ),
    )

    assert repo.hook_events[0]["payload"] == {"git_head": "abc1234", "agent": "codex"}
    assert repo.session_boundaries[0]["client_name"] == "codex"


@pytest.mark.asyncio
async def test_session_start_names_the_person_and_the_tenant() -> None:
    """The session is born here, so it must be born with a whole identity.

    An interactive client never reaches the MCP boundary detector, so nothing
    downstream fills these fields in later: whatever SESSION_START omits is
    missing from that session for its entire life. Omitting them was invisible
    because it degraded into something plausible — the sessions list, holding a
    user_id it could not render, displayed the CLIENT ("claude-code") in a
    column headed User, so a screen full of software names read as a screen
    full of people. company_id going NULL was quieter still: it is the tenant
    scope every read path filters on (ADR-041).
    """
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    await handler.record_client_hook_event(
        RecordClientHookEventRequest(
            session_id="claude-conv-456",
            user_id="11111111-2222-3333-4444-555555555555",
            user_name="dev@example.com",
            company_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            event_type=ClientHookEventType.SESSION_START,
            occurred_at=Timestamp(seconds=1_000_000),
            payload={"git_head": "abc1234"},
        ),
    )

    boundary = repo.session_boundaries[0]
    assert boundary["user_name"] == "dev@example.com"
    assert boundary["company_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    # The client is still recorded — it answers a different question than
    # "who", and keeping both is what stops one standing in for the other.
    assert boundary["client_name"] == "claude-code"


@pytest.mark.asyncio
async def test_session_start_hook_swallows_boundary_failure() -> None:
    """Hook event is persisted even if the START boundary upsert raises."""

    class FlakyRepo(FakeRepository):
        async def upsert_session_boundary(self, **_kwargs: Any) -> None:
            raise RuntimeError("DB hiccup")

    repo = FlakyRepo()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="claude-conv-123",
        event_type=ClientHookEventType.SESSION_START,
        occurred_at=Timestamp(seconds=1_000_000),
        payload={"git_head": "abc"},
    )
    # Must not propagate — the hook event itself succeeded.
    await handler.record_client_hook_event(request)
    assert len(repo.hook_events) == 1


@pytest.mark.asyncio
async def test_client_hook_event_rejects_missing_session_id() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    request = RecordClientHookEventRequest(
        session_id="",
        event_type=ClientHookEventType.FILE_READ,
    )
    with pytest.raises(grpclib.GRPCError):
        await handler.record_client_hook_event(request)


@pytest.mark.asyncio
async def test_batch_size_limit_raises_resource_exhausted() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    oversized = RecordMcpToolCallBatchRequest(
        events=[_valid_event() for _ in range(10_001)],
    )
    with pytest.raises(grpclib.GRPCError) as excinfo:
        await handler.record_mcp_tool_call_batch(oversized)
    assert excinfo.value.status == grpclib.const.Status.RESOURCE_EXHAUSTED


# Fallback to anyio/asyncio event loop for async tests
pytest_plugins = ("pytest_asyncio",)


# ---------------------------------------------------------------------------
# The two time axes (AF-93)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_client_stamped_call_keeps_the_client_clock() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    await handler.record_mcp_tool_call_batch(
        RecordMcpToolCallBatchRequest(
            events=[_valid_event(started_at=Timestamp(seconds=1_000_000))],
        ),
    )

    row = repo.tool_call_batches[0][0]
    assert row["clock_source"] == "client"
    assert row["started_at"] == datetime.fromtimestamp(1_000_000, tz=UTC)
    # The receipt axis is real and separate — this row is decades late.
    assert row["received_at"] > row["started_at"]


@pytest.mark.asyncio
async def test_an_unstamped_hook_event_is_stored_and_admits_it() -> None:
    """The control case: no client clock must not cost the event, nor invent one.

    A hook installed before it learned to send a time is real work. Storing the row
    while marking it receipt-timed keeps the data AND keeps the claim honest, which
    is the difference between this and the previous behaviour — where api-gateway's
    clock was written into a column every reader treats as the client's.
    """
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    await handler.record_client_hook_event(
        RecordClientHookEventRequest(
            session_id="sess-1",
            event_type=ClientHookEventType.FILE_READ,
            payload={"file_path": "a.py"},
        ),
    )

    event = repo.hook_events[0]
    assert event["clock_source"] == "receipt"
    assert event["occurred_at"] == event["received_at"]


@pytest.mark.asyncio
async def test_lag_is_observed_only_where_a_lag_was_measured() -> None:
    """A receipt-timed row must add NO observation, not a zero one.

    Zeros here are what made `ingest_lag_seconds{kind="client_hook_event"}` report
    0.48 s of "lag" that was really api-gateway flooring to whole seconds: the
    histogram was measuring its own bookkeeping and could never have shown a delay.
    """
    from ai_council_telemetry.metrics import ingest_lag_seconds  # noqa: PLC0415

    def _count() -> float:
        return sum(
            sample.value
            for family in ingest_lag_seconds.collect()
            for sample in family.samples
            if sample.name.endswith("_count")
            and sample.labels.get("kind") == "client_hook_event"
        )

    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    before = _count()
    await handler.record_client_hook_event(
        RecordClientHookEventRequest(
            session_id="sess-1",
            event_type=ClientHookEventType.FILE_READ,
        ),
    )
    unstamped = _count()
    await handler.record_client_hook_event(
        RecordClientHookEventRequest(
            session_id="sess-1",
            event_type=ClientHookEventType.FILE_READ,
            occurred_at=Timestamp(seconds=1_000_000),
        ),
    )
    stamped = _count()

    assert unstamped == before, "a receipt-timed event was counted as a lag sample"
    assert stamped == before + 1, "a client-timed event was not observed"


# ---------------------------------------------------------------------------
# Reported losses become rows (AF-94)
# ---------------------------------------------------------------------------


def _gap(**overrides: Any) -> Any:  # noqa: ANN401
    from ai_council_proto.ai_council.telemetry.v1 import IngestGap

    defaults: dict[str, Any] = {
        "reason": "flush_failed",
        "event_count": 7,
        "first_at": Timestamp(seconds=1_000_000),
        "last_at": Timestamp(seconds=1_000_060),
        "company_id": "11111111-2222-3333-4444-555555555555",
    }
    defaults.update(overrides)
    return IngestGap(**defaults)


@pytest.mark.asyncio
async def test_a_reported_gap_is_persisted_with_its_event_window() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    await handler.record_mcp_tool_call_batch(
        RecordMcpToolCallBatchRequest(events=[_valid_event()], gaps=[_gap()]),
    )

    assert len(repo.ingest_gaps) == 1
    row = repo.ingest_gaps[0]
    assert row["reason"] == "flush_failed"
    assert row["event_count"] == 7
    assert row["company_id"] == "11111111-2222-3333-4444-555555555555"
    # The EVENT window, not the moment the producer gave up: a reader asks whether a
    # gap overlaps the window they are showing.
    assert row["first_at"] == datetime.fromtimestamp(1_000_000, tz=UTC)
    assert row["last_at"] == datetime.fromtimestamp(1_000_060, tz=UTC)


@pytest.mark.asyncio
async def test_a_gap_arrives_even_with_no_events_to_carry_it() -> None:
    """The shutdown case: the producer's last word is a report and nothing else.

    The handler used to return immediately on an empty batch, so this request would
    have been answered without reading it.
    """
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    response = await handler.record_mcp_tool_call_batch(
        RecordMcpToolCallBatchRequest(events=[], gaps=[_gap(event_count=3)]),
    )

    assert response.accepted_count == 0
    assert [row["event_count"] for row in repo.ingest_gaps] == [3]


@pytest.mark.asyncio
async def test_a_gap_that_cannot_be_stored_fails_the_call() -> None:
    """The control case, and the point of the whole change.

    The producer clears its gap only when this RPC succeeds. Swallowing the write
    error would let the single record of a real loss vanish while the producer
    believed it had handed it over — the same silence one layer down.
    """
    repo = FakeRepository()
    repo.gaps_raise = True
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError):
        await handler.record_mcp_tool_call_batch(
            RecordMcpToolCallBatchRequest(events=[_valid_event()], gaps=[_gap()]),
        )
    assert repo.tool_call_batches == [], "events must not land while the gap is lost"


@pytest.mark.asyncio
async def test_an_empty_gap_is_not_written() -> None:
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    await handler.record_mcp_tool_call_batch(
        RecordMcpToolCallBatchRequest(events=[], gaps=[_gap(event_count=0)]),
    )
    assert repo.ingest_gaps == []


# ---------------------------------------------------------------------------
# The dropped-key warning stops repeating itself (AF-113)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_dropped_key_warning_is_said_once_per_window(caplog) -> None:  # noqa: ANN001
    """A docstring promised a one-shot warning that no code implemented.

    A client one version behind sends the same extra key on EVERY Read, so the guard
    wrote a line per file read forever — and a log nobody can read is a log nobody
    reads. The COUNT still rises on every event; only the repetition stops.
    """
    import ai_council_telemetry.grpc_handlers.ingest as ingest_module

    ingest_module._skew_last_logged.clear()  # noqa: SLF001
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    async def _send(payload: dict[str, str]) -> None:
        await handler.record_client_hook_event(
            RecordClientHookEventRequest(
                session_id="sess-1",
                event_type=ClientHookEventType.FILE_READ,
                payload=payload,
                occurred_at=Timestamp(seconds=1_000_000),
            ),
        )

    with caplog.at_level("WARNING"):
        await _send({"file_path": "a.py", "prompt": "secret"})
        await _send({"file_path": "b.py", "prompt": "secret"})
    repeated = [r for r in caplog.records if "unknown client_hook_event" in r.message]
    assert len(repeated) == 1, f"warned {len(repeated)} times for one skew"

    # Control: a DIFFERENT key set is a different skew and must still be reported.
    caplog.clear()
    with caplog.at_level("WARNING"):
        await _send({"file_path": "c.py", "diff": "..."})
    fresh = [r for r in caplog.records if "unknown client_hook_event" in r.message]
    assert len(fresh) == 1

    # And the payload itself is still stripped every time — dedup is about the log.
    assert all(set(e["payload"] or {}) <= {"file_path"} for e in repo.hook_events)



@pytest.mark.asyncio
async def test_a_kind_outside_the_set_is_kept_and_named_once_per_window(caplog) -> None:  # noqa: ANN001
    """The call counts (as `unknown`), and the log says what was actually sent — once."""
    import ai_council_telemetry.grpc_handlers.ingest as ingest_module

    ingest_module._skew_last_logged.clear()  # noqa: SLF001
    repo = FakeRepository()
    handler = IngestHandler(repo)  # type: ignore[arg-type]

    with caplog.at_level("WARNING"):
        for _ in range(3):
            await handler.record_mcp_tool_call_batch(
                RecordMcpToolCallBatchRequest(events=[_valid_event(run_kind="nightly")]),
            )
    stored = [row["run_kind"] for batch in repo.tool_call_batches for row in batch]
    assert stored == ["unknown", "unknown", "unknown"]
    named = [r for r in caplog.records if "run_kind='nightly'" in r.getMessage()]
    assert len(named) == 1, f"named {len(named)} times for one skew"

    # Control: a value inside the set says nothing at all.
    caplog.clear()
    with caplog.at_level("WARNING"):
        await handler.record_mcp_tool_call_batch(
            RecordMcpToolCallBatchRequest(events=[_valid_event(run_kind="job")]),
        )
    assert not [r for r in caplog.records if "closed set" in r.getMessage()]
    assert repo.tool_call_batches[-1][-1]["run_kind"] == "job"
