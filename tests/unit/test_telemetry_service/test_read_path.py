"""Unit tests for read-path handlers: workflow funnel + A/B comparison.

Tests exercise the gRPC handler logic with a fake repository, verifying
funnel step computation, cohort assignment determinism, and edge cases
(empty data, single-cohort).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import (
    GetAbComparisonRequest,
    GetSessionTimelineRequest,
    GetSlowestToolsRequest,
    GetWorkflowFunnelRequest,
    ListActiveSessionsRequest,
)
from ai_council_shared.tenant_scope import scope_every_company, scope_for_company
from ai_council_telemetry.grpc_handlers.converters import ts_to_datetime
from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler
from ai_council_telemetry.storage.analytics_storage import SlowToolRow
from ai_council_telemetry.storage.session_read_storage import ActiveSessionRow

# ---------------------------------------------------------------------------
# Fake repository
# ---------------------------------------------------------------------------


@dataclass
class FakeSessionOutcomeRow:
    """Mirrors the dataclass returned by the real repository."""

    session_id: str
    metric_value: float
    experiment_id: str


@dataclass
class FakeFunnelData:
    """Mirrors FunnelData from analytics_storage."""

    total_sessions: int = 0
    with_search: int = 0
    with_pre_edit_check: int = 0
    with_edit: int = 0
    with_checklist: int = 0
    completed: int = 0


class FakeRepository:
    """In-memory repository double for read-path testing."""

    def __init__(self) -> None:
        self.funnel_data: FakeFunnelData = FakeFunnelData()
        self.ab_data: list[FakeSessionOutcomeRow] = []
        self.active_sessions: list[Any] = []
        self.timeline_entries: list[Any] = []
        self.timeline_total: int | None = None
        self.timeline_older_cursor = ""
        self.timeline_newer_cursor = ""
        self.slowest_tools: list[SlowToolRow] = []
        self.slowest_tools_calls: list[dict[str, Any]] = []
        self.dropped_events: int = 0
        self.dropped_events_calls: list[dict[str, Any]] = []
        self.dropped_range_calls: list[dict[str, Any]] = []
        self.gap_rows: list[Any] = []
        self.gap_calls: list[dict[str, Any]] = []
        # A span the session actually had. `None` stands for "unknown session, or one
        # this caller may not see" — the two the repository deliberately cannot tell
        # apart, because telling them apart would confirm the session exists.
        self.span: tuple[datetime, datetime] | None = (
            datetime(2026, 3, 10, 12, 0, tzinfo=UTC),
            datetime(2026, 3, 10, 13, 0, tzinfo=UTC),
        )
        self.span_calls: list[dict[str, Any]] = []
        self.list_sessions_calls: list[dict[str, Any]] = []
        self.timeline_calls: list[dict[str, Any]] = []

    async def get_workflow_funnel(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        experiment_id: str | None = None,
        cohort: str | None = None,
    ) -> FakeFunnelData:
        return self.funnel_data

    async def count_dropped_events(
        self,
        *,
        company_id: str | None = None,
        window_days: int = 30,
    ) -> int:
        self.dropped_events_calls.append(
            {"company_id": company_id, "window_days": window_days},
        )
        return self.dropped_events

    async def count_dropped_events_in_range(
        self,
        *,
        company_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> int:
        self.dropped_range_calls.append(
            {"company_id": company_id, "start": start, "end": end},
        )
        return self.dropped_events

    async def gaps_overlapping(
        self,
        *,
        company_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Any]:
        self.gap_calls.append(
            {"company_id": company_id, "start": start, "end": end},
        )
        return self.gap_rows

    async def session_span(
        self, session_id: str, *, company_id: str | None = None,
    ) -> tuple[datetime, datetime] | None:
        self.span_calls.append({"session_id": session_id, "company_id": company_id})
        return self.span

    async def get_ab_comparison_data(
        self,
        *,
        experiment_id: str,
        metric_name: str,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        company_id: str | None = None,
    ) -> list[FakeSessionOutcomeRow]:
        return self.ab_data

    async def list_active_sessions(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> list[Any]:
        self.list_sessions_calls.append({"company_id": company_id})
        return self.active_sessions

    async def get_session_timeline(
        self,
        session_id: str,
        *,
        company_id: str | None = None,
        limit: int | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> Any:
        # Answers with the real `TimelinePage`, and refuses a cursor the real `parse_cursor`
        # refuses: a double that accepts anything would vouch for a handler that never
        # classifies the refusal.
        from ai_council_telemetry.storage.session_read_storage import TimelinePage
        from ai_council_telemetry.timeline_cursor import parse_cursor

        for cursor in (before, after):
            if cursor:
                parse_cursor(cursor)
        self.timeline_calls.append({
            "session_id": session_id,
            "company_id": company_id,
            "limit": limit,
            "before": before,
            "after": after,
        })
        return TimelinePage(
            entries=self.timeline_entries,
            total=self.timeline_total
            if self.timeline_total is not None
            else len(self.timeline_entries),
            older_cursor=self.timeline_older_cursor,
            newer_cursor=self.timeline_newer_cursor,
        )

    async def get_slowest_tools(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        limit: int = 5,
    ) -> list[SlowToolRow]:
        self.slowest_tools_calls.append(
            {"project_id": project_id, "company_id": company_id, "limit": limit},
        )
        return list(self.slowest_tools)


# ---------------------------------------------------------------------------
# Workflow funnel tests
# ---------------------------------------------------------------------------


class TestGetWorkflowFunnel:
    """Tests for GetWorkflowFunnel handler."""

    @pytest.mark.asyncio
    async def test_returns_correct_step_counts(self) -> None:
        repo = FakeRepository()
        repo.funnel_data = FakeFunnelData(
            total_sessions=100,
            with_search=80,
            with_pre_edit_check=60,
            with_edit=50,
            with_checklist=30,
            completed=20,
        )
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetWorkflowFunnelRequest(
            project_id="proj-1",
            from_=Timestamp(seconds=1_000_000),
            to=Timestamp(seconds=2_000_000),
            scope=scope_every_company(),
        )
        response = await handler.get_workflow_funnel(request)

        assert response.total_sessions == 100
        assert len(response.steps) == 6

        expected_counts = [100, 80, 60, 50, 30, 20]
        for step, expected in zip(response.steps, expected_counts, strict=False):
            assert step.reached_count == expected

    @pytest.mark.asyncio
    async def test_conversion_rates_computed_correctly(self) -> None:
        repo = FakeRepository()
        repo.funnel_data = FakeFunnelData(
            total_sessions=100,
            with_search=80,
            with_pre_edit_check=40,
            with_edit=20,
            with_checklist=10,
            completed=5,
        )
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetWorkflowFunnelRequest(
            project_id="proj-1", scope=scope_every_company(),
        )
        response = await handler.get_workflow_funnel(request)

        # First step: conversion_from_previous = 1.0
        assert response.steps[0].conversion_from_previous == 1.0
        # 80/100 = 0.8
        assert abs(response.steps[1].conversion_from_previous - 0.8) < 1e-6
        # 40/80 = 0.5
        assert abs(response.steps[2].conversion_from_previous - 0.5) < 1e-6
        # 20/40 = 0.5
        assert abs(response.steps[3].conversion_from_previous - 0.5) < 1e-6

    @pytest.mark.asyncio
    async def test_empty_funnel_returns_zero_counts(self) -> None:
        repo = FakeRepository()
        repo.funnel_data = FakeFunnelData()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetWorkflowFunnelRequest(scope=scope_every_company())
        response = await handler.get_workflow_funnel(request)

        assert response.total_sessions == 0
        assert len(response.steps) == 6
        for step in response.steps:
            assert step.reached_count == 0

    @pytest.mark.asyncio
    async def test_step_names_are_correct(self) -> None:
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetWorkflowFunnelRequest(scope=scope_every_company())
        response = await handler.get_workflow_funnel(request)

        names = [s.name for s in response.steps]
        assert names == [
            "sessions",
            "first_search",
            "pre_edit_check",
            "edit",
            "checklist",
            "completed",
        ]


# ---------------------------------------------------------------------------
# A/B comparison tests
# ---------------------------------------------------------------------------


class TestListActiveSessions:
    """Tests for ListActiveSessions handler — propagates all counters."""

    @pytest.mark.asyncio
    async def test_propagates_tool_calls_and_latency(self) -> None:
        repo = FakeRepository()
        repo.active_sessions = [
            ActiveSessionRow(
                session_id="s1",
                project_id="p1",
                user_id="u1",
                user_name="alice",
                client_name="claude-code",
                started_at=datetime.fromtimestamp(1_700_000_000),
                last_activity_at=datetime.fromtimestamp(1_700_000_500),
                edited_files_count=3,
                tool_calls_so_far=12,
                latency_p50_ms=180,
                latency_p95_ms=620,
                latency_max_ms=2400,
            ),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        response = await handler.list_active_sessions(
            ListActiveSessionsRequest(project_id="", scope=scope_every_company()),
        )

        assert len(response.sessions) == 1
        s = response.sessions[0]
        # Regression guard: was hardcoded to 0 in read_path.py:186 prior fix.
        assert s.tool_calls_so_far == 12
        assert s.edited_files_count == 3
        assert s.latency_p50_ms == 180
        assert s.latency_p95_ms == 620
        assert s.latency_max_ms == 2400

    @pytest.mark.asyncio
    async def test_company_id_forwarded_to_repo(self) -> None:
        # ADR-041 phase 7.4: the read handler forwards the request's company filter.
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]
        await handler.list_active_sessions(
            ListActiveSessionsRequest(scope=scope_for_company("co-9")),
        )
        assert repo.list_sessions_calls[-1]["company_id"] == "co-9"

    @pytest.mark.asyncio
    async def test_an_explicit_cross_tenant_pass_becomes_no_filter(self) -> None:
        """``None`` at the repository means "no WHERE clause" — and since
        ADR-065 it is reachable ONLY from a scope that said ``all_companies``
        out loud. The unscoped request no longer gets here at all; that case
        is covered by test_unscoped_reads_are_refused.py."""
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]
        await handler.list_active_sessions(
            ListActiveSessionsRequest(scope=scope_every_company()),
        )
        assert repo.list_sessions_calls[-1]["company_id"] is None


class TestGetSlowestTools:
    """Tests for GetSlowestTools handler — limit clamping + propagation."""

    @pytest.mark.asyncio
    async def test_returns_tools_in_response_order(self) -> None:
        repo = FakeRepository()
        repo.slowest_tools = [
            SlowToolRow(tool_name="search_code", latency_p95_ms=2400, call_count=42),
            SlowToolRow(tool_name="brief_me_on", latency_p95_ms=1800, call_count=17),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        response = await handler.get_slowest_tools(GetSlowestToolsRequest(limit=5, scope=scope_every_company()))

        assert len(response.tools) == 2
        assert response.tools[0].tool_name == "search_code"
        assert response.tools[0].latency_p95_ms == 2400
        assert response.tools[0].call_count == 42

    @pytest.mark.asyncio
    async def test_default_limit_when_zero_or_negative(self) -> None:
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        await handler.get_slowest_tools(GetSlowestToolsRequest(limit=0, scope=scope_every_company()))
        await handler.get_slowest_tools(GetSlowestToolsRequest(limit=-3, scope=scope_every_company()))

        # Both fall back to default 5.
        assert repo.slowest_tools_calls == [
            {"project_id": None, "company_id": None, "limit": 5},
            {"project_id": None, "company_id": None, "limit": 5},
        ]

    @pytest.mark.asyncio
    async def test_limit_capped_at_20(self) -> None:
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        await handler.get_slowest_tools(GetSlowestToolsRequest(limit=999, scope=scope_every_company()))

        assert repo.slowest_tools_calls[0]["limit"] == 5  # falls back to default


class TestGetAbComparison:
    """Tests for GetAbComparison handler."""

    @pytest.mark.asyncio
    async def test_assigns_cohorts_deterministically(self) -> None:
        """Same session_id + experiment_id always gets same cohort."""
        repo = FakeRepository()
        repo.ab_data = [
            FakeSessionOutcomeRow(
                session_id="sess-1", metric_value=10.0, experiment_id="exp-1",
            ),
            FakeSessionOutcomeRow(
                session_id="sess-2", metric_value=20.0, experiment_id="exp-1",
            ),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetAbComparisonRequest(
            experiment_id="exp-1",
            metric_name="smells_introduced",
            scope=scope_every_company(),
        )
        resp1 = await handler.get_ab_comparison(request)
        resp2 = await handler.get_ab_comparison(request)

        # Same input => same output
        assert resp1.cohort_a.n == resp2.cohort_a.n
        assert resp1.cohort_b.n == resp2.cohort_b.n
        assert resp1.cohort_a.mean == resp2.cohort_a.mean

    @pytest.mark.asyncio
    async def test_computes_correct_stats(self) -> None:
        """Verify mean/median computation with known data."""
        repo = FakeRepository()
        # Create enough sessions to guarantee both cohorts have data
        repo.ab_data = [
            FakeSessionOutcomeRow(
                session_id=f"sess-{i}", metric_value=float(i), experiment_id="exp-1",
            )
            for i in range(20)
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetAbComparisonRequest(
            experiment_id="exp-1",
            metric_name="smells_introduced",
            scope=scope_every_company(),
        )
        response = await handler.get_ab_comparison(request)

        assert response.experiment_id == "exp-1"
        assert response.metric_name == "smells_introduced"
        # Both cohorts should have some sessions
        total = response.cohort_a.n + response.cohort_b.n
        assert total == 20
        assert response.cohort_a.n > 0
        assert response.cohort_b.n > 0
        assert response.test_method == "mann_whitney_u"

    @pytest.mark.asyncio
    async def test_the_p_value_is_the_one_the_service_image_computes(self) -> None:
        """The telemetry image installs no scipy, so the shared development environment must not
        answer with another test just because something else in the workspace installed it."""
        from ai_council_telemetry.grpc_handlers.read_path import _assign_cohort, _simplified_mann_whitney

        repo = FakeRepository()
        repo.ab_data = [
            FakeSessionOutcomeRow(session_id=f"sess-{i}", metric_value=float(i % 7), experiment_id="exp-1")
            for i in range(40)
        ]
        cohorts: dict[str, list[float]] = {"A": [], "B": []}
        for row in repo.ab_data:
            cohorts[_assign_cohort("exp-1", row.session_id)].append(row.metric_value)
        expected_u, expected_p = _simplified_mann_whitney(cohorts["A"], cohorts["B"])

        response = await ReadPathHandler(repo).get_ab_comparison(  # type: ignore[arg-type]
            GetAbComparisonRequest(experiment_id="exp-1", metric_name="m", scope=scope_every_company()),
        )

        assert (response.test_statistic, response.p_value) == pytest.approx((expected_u, expected_p))

    @pytest.mark.asyncio
    async def test_empty_data_returns_zero_stats(self) -> None:
        repo = FakeRepository()
        repo.ab_data = []
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetAbComparisonRequest(
            experiment_id="exp-1",
            metric_name="smells_introduced",
            scope=scope_every_company(),
        )
        response = await handler.get_ab_comparison(request)

        assert response.cohort_a.n == 0
        assert response.cohort_b.n == 0
        assert response.p_value == 1.0
        assert response.is_significant is False

    @pytest.mark.asyncio
    async def test_single_cohort_returns_no_significance(self) -> None:
        """When all sessions land in one cohort, p_value should be 1.0."""
        repo = FakeRepository()
        # Single session => only one cohort
        repo.ab_data = [
            FakeSessionOutcomeRow(
                session_id="only-one", metric_value=5.0, experiment_id="exp-single",
            ),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        request = GetAbComparisonRequest(
            experiment_id="exp-single",
            metric_name="smells_introduced",
            scope=scope_every_company(),
        )
        response = await handler.get_ab_comparison(request)

        assert response.is_significant is False
        assert response.p_value == 1.0


def test_every_funnel_step_names_a_field_the_aggregate_actually_has() -> None:
    """The pairing is checked against the PRODUCER, not against a second list here.

    `_FUNNEL_STEPS` joins a wire name to a `FunnelData` attribute, and the handler reads
    that attribute with `getattr`. A typo there is invisible to pyright and would surface
    at request time as `AttributeError` — on the live funnel, not in a test. So the field
    names are checked against the dataclass itself: restating them in this file would be
    the same hand-maintained list one layer over, written by whoever made the typo.

    The reverse direction is deliberately NOT asserted. `FunnelData` may legitimately grow
    a field the funnel does not render as a step; requiring every field to be a step would
    fail correct work, which is how a gate gets edited until it fails nothing.
    """
    from dataclasses import fields

    from ai_council_telemetry.grpc_handlers.read_path import _FUNNEL_STEPS
    from ai_council_telemetry.storage.analytics_storage import FunnelData

    available = {f.name for f in fields(FunnelData)}
    assert available, "FunnelData exposed no fields — the check below would assert nothing"

    missing = [field for _name, field in _FUNNEL_STEPS if field not in available]
    assert not missing, (
        f"these funnel steps name a field FunnelData does not have: {missing}. "
        f"FunnelData carries {sorted(available)}"
    )
    # Names travel on the wire and reach a label map in the UI, so a duplicate would
    # silently render one step twice and drop the other.
    names = [name for name, _field in _FUNNEL_STEPS]
    assert len(names) == len(set(names)), f"duplicate funnel step name in {names}"


class TestSlowestToolsCarriesItsCoverage:
    """AF-371: loss here does not shrink a sample, it REMOVES a row.

    A tool that lost four calls falls under the five-call floor and disappears, so
    the list reads as "these are the slowest" with the slow one simply absent. A
    vanished row cannot carry its own marker — hence a panel-level figure.
    """

    @pytest.mark.asyncio
    async def test_the_lost_event_count_rides_with_the_list(self) -> None:
        repo = FakeRepository()
        repo.dropped_events = 7
        repo.slowest_tools = [
            SlowToolRow(tool_name="search_code", latency_p95_ms=2400, call_count=42),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        response = await handler.get_slowest_tools(
            GetSlowestToolsRequest(limit=5, scope=scope_every_company()),
        )

        assert response.dropped_events == 7

    @pytest.mark.asyncio
    async def test_control_a_clean_window_reports_zero(self) -> None:
        """Without this, a hardcoded 7 would satisfy the test above."""
        repo = FakeRepository()
        repo.dropped_events = 0
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        response = await handler.get_slowest_tools(
            GetSlowestToolsRequest(limit=5, scope=scope_every_company()),
        )

        assert response.dropped_events == 0

    @pytest.mark.asyncio
    async def test_the_gap_is_asked_over_this_window_not_the_default(self) -> None:
        """The sharp one: a wired-but-wrong window reports a real number about
        another period, and nothing on the panel would say so. This list is fixed
        at 24h, so the gap must be asked for one day — never the 30-day default.
        """
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        await handler.get_slowest_tools(
            GetSlowestToolsRequest(limit=5, scope=scope_every_company()),
        )

        assert repo.dropped_events_calls == [{"company_id": None, "window_days": 1}]


class TestWorkflowFunnelCarriesItsCoverage:
    """AF-371: every funnel step counts sessions that REACHED it.

    A lost event removes a session from a step it did reach, so each conversion is
    under-reported — and the direction is the one that reads as health. This is the
    sharpest of the owed set because the weekly report writes these numbers into a
    knowledge entry: once stored, the figure outlives the query and is cited with no
    way back to the window it was measured over.
    """

    @pytest.mark.asyncio
    async def test_the_lost_event_count_rides_with_the_funnel(self) -> None:
        repo = FakeRepository()
        repo.dropped_events = 23
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        response = await handler.get_workflow_funnel(
            GetWorkflowFunnelRequest(scope=scope_every_company()),
        )

        assert response.dropped_events == 23

    @pytest.mark.asyncio
    async def test_control_a_clean_range_reports_zero(self) -> None:
        """Without this, a hardcoded 23 would satisfy the assertion above."""
        repo = FakeRepository()
        repo.dropped_events = 0
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        response = await handler.get_workflow_funnel(
            GetWorkflowFunnelRequest(scope=scope_every_company()),
        )

        assert response.dropped_events == 0

    @pytest.mark.asyncio
    async def test_the_gap_is_asked_over_this_requests_own_range(self) -> None:
        """The sharp one, and it differs from every other coverage surface here.

        The funnel's range comes from the request, so the trailing-window count is
        the wrong question: it would answer truthfully about the last thirty days
        while the funnel described March. The range primitive must be asked, with
        this request's own bounds — and a bound the caller omitted must travel as
        `None` (unbounded) rather than being filled in with "now".
        """
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]
        start = datetime(2026, 3, 1, tzinfo=UTC)
        end = datetime(2026, 3, 31, tzinfo=UTC)

        await handler.get_workflow_funnel(
            GetWorkflowFunnelRequest(
                scope=scope_every_company(),
                from_=Timestamp(seconds=int(start.timestamp())),
                to=Timestamp(seconds=int(end.timestamp())),
            ),
        )

        assert repo.dropped_events_calls == [], (
            "the trailing-window count answers about a period the funnel is not "
            "describing"
        )
        assert repo.dropped_range_calls == [
            {"company_id": None, "start": start, "end": end},
        ]

    @pytest.mark.asyncio
    async def test_an_omitted_bound_travels_as_unbounded(self) -> None:
        """A funnel with no `to` covers everything up to now AND everything after a
        clock skew; substituting a timestamp would quietly exclude the gaps nearest
        the edge, which are the ones a reader is most likely to be looking at.
        """
        repo = FakeRepository()
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        await handler.get_workflow_funnel(
            GetWorkflowFunnelRequest(scope=scope_every_company()),
        )

        assert repo.dropped_range_calls == [
            {"company_id": None, "start": None, "end": None},
        ]


@dataclass
class _Gap:
    """Stands in for `IngestGapRow` — the interval a session's span is checked against."""

    first_at: datetime
    last_at: datetime
    event_count: int
    reason: str = "flush_failed"


class TestSessionSurfacesCarryTheirOwnCoverage:
    """AF-371, the two surfaces whose coverage is per-SESSION, not per-company.

    A company-wide total is the wrong figure on a session row: on a busy tenant it
    would mark every row alike, including sessions that ran nowhere near the loss. The
    question each of these asks is whether a recorded gap overlaps THIS session's own
    span, and they then answer it in different shapes — a count for the list, the
    intervals themselves for the feed, because a reader looking at events needs to
    know WHERE the hole is and a number in a corner cannot say.
    """

    @pytest.mark.asyncio
    async def test_a_session_is_marked_only_by_a_gap_inside_its_own_span(self) -> None:
        repo = FakeRepository()
        started = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
        last_seen = datetime(2026, 3, 10, 13, 0, tzinfo=UTC)
        repo.active_sessions = [
            ActiveSessionRow(
                session_id="s-1", project_id="p", user_id="u", user_name="u@x",
                client_name="claude-code", started_at=started,
                last_activity_at=last_seen, edited_files_count=0,
                tool_calls_so_far=9, latency_p50_ms=1, latency_p95_ms=2,
                latency_max_ms=3,
            ),
        ]
        repo.gap_rows = [
            # inside the span
            _Gap(started + timedelta(minutes=10), started + timedelta(minutes=11), 4),
            # a day later — belongs to some other session entirely
            _Gap(started + timedelta(days=1), started + timedelta(days=1), 99),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        resp = await handler.list_active_sessions(
            ListActiveSessionsRequest(scope=scope_every_company()),
        )

        assert resp.sessions[0].dropped_events == 4, (
            "only the gap overlapping this session's span; the later one would mark "
            "a session that cannot have been affected by it"
        )

    @pytest.mark.asyncio
    async def test_control_a_session_beside_no_gap_is_not_marked(self) -> None:
        """Without this, returning the ledger's whole sum would satisfy the test above."""
        repo = FakeRepository()
        started = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
        repo.active_sessions = [
            ActiveSessionRow(
                session_id="s-1", project_id="p", user_id="u", user_name="u@x",
                client_name="claude-code", started_at=started,
                last_activity_at=started + timedelta(minutes=5), edited_files_count=0,
                tool_calls_so_far=9, latency_p50_ms=1, latency_p95_ms=2,
                latency_max_ms=3,
            ),
        ]
        repo.gap_rows = [_Gap(started - timedelta(days=3), started - timedelta(days=3), 99)]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        resp = await handler.list_active_sessions(
            ListActiveSessionsRequest(scope=scope_every_company()),
        )

        assert resp.sessions[0].dropped_events == 0

    @pytest.mark.asyncio
    async def test_the_ledger_is_read_once_for_the_whole_page(self) -> None:
        """A page holds up to 200 rows; one query per row would be 200 queries.

        The ledger is a handful of rows a year by construction, so it is fetched once
        and each session intersected in Python. Asserting the CALL COUNT rather than
        the values, because a per-row implementation returns the same numbers and
        differs only in what it costs.
        """
        repo = FakeRepository()
        started = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
        repo.active_sessions = [
            ActiveSessionRow(
                session_id=f"s-{i}", project_id="p", user_id="u", user_name="u@x",
                client_name="claude-code", started_at=started,
                last_activity_at=started + timedelta(minutes=5), edited_files_count=0,
                tool_calls_so_far=1, latency_p50_ms=1, latency_p95_ms=1,
                latency_max_ms=1,
            )
            for i in range(5)
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        await handler.list_active_sessions(
            ListActiveSessionsRequest(scope=scope_every_company()),
        )

        assert len(repo.gap_calls) == 1, (
            f"asked the ledger {len(repo.gap_calls)} times for "
            f"{len(repo.active_sessions)} sessions"
        )

    @pytest.mark.asyncio
    async def test_the_timeline_carries_intervals_not_a_total(self) -> None:
        repo = FakeRepository()
        first = datetime(2026, 3, 10, 12, 30, tzinfo=UTC)
        last = datetime(2026, 3, 10, 12, 31, tzinfo=UTC)
        repo.gap_rows = [_Gap(first, last, 7, "queue_full")]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        resp = await handler.get_session_timeline(
            GetSessionTimelineRequest(session_id="s-1", scope=scope_every_company()),
        )

        assert len(resp.gaps) == 1
        gap = resp.gaps[0]
        assert gap.event_count == 7
        assert gap.reason == "queue_full", (
            "the reason travels: 'the queue overflowed' and 'the flush failed' are "
            "different stories for whoever has to act on the hole"
        )
        assert ts_to_datetime(gap.first_at) == first
        assert ts_to_datetime(gap.last_at) == last

    @pytest.mark.asyncio
    async def test_a_gap_is_never_folded_into_the_entries(self) -> None:
        """The load-bearing separation.

        Anything walking `entries` counts things that HAPPENED. A gap put in there
        would be counted as an event by every such reader — the exact inversion this
        field exists to prevent, arrived at from the other side.
        """
        repo = FakeRepository()
        moment = datetime(2026, 3, 10, 12, 30, tzinfo=UTC)
        repo.gap_rows = [_Gap(moment, moment, 7)]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        resp = await handler.get_session_timeline(
            GetSessionTimelineRequest(session_id="s-1", scope=scope_every_company()),
        )

        assert resp.entries == []
        assert len(resp.gaps) == 1

    @pytest.mark.asyncio
    async def test_the_ledger_is_asked_over_the_session_s_recorded_span(self) -> None:
        """The bounds are the assertion, because the store is what applies them.

        This handler cannot narrow the rows itself — it asks a range and renders what
        comes back — so the only thing it can get wrong here is WHICH range, and that
        is what a fake can see. Whether the store then honours it is held one layer
        down, by `gaps_overlapping`'s own test against a real database.

        The span comes from `session_span` rather than from the entries just fetched:
        a session whose opening calls were dropped has a timeline that starts after
        the loss, so entry-derived bounds would exclude the very gap being looked for.
        """
        repo = FakeRepository()
        started = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)
        ended = datetime(2026, 3, 10, 9, 45, tzinfo=UTC)
        repo.span = (started, ended)
        repo.gap_rows = [_Gap(started, started + timedelta(minutes=1), 3)]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        await handler.get_session_timeline(
            GetSessionTimelineRequest(session_id="s-1", scope=scope_for_company("co-9")),
        )

        assert repo.span_calls == [{"session_id": "s-1", "company_id": "co-9"}]
        assert repo.gap_calls == [
            {"company_id": "co-9", "start": started, "end": ended},
        ]

    @pytest.mark.asyncio
    async def test_a_session_the_caller_may_not_see_gets_no_gaps_and_no_query(self) -> None:
        """An unknown span is not an open range.

        `session_span` answers `None` for a session that does not exist AND for one
        outside the caller's tenant — the same answer on purpose, because telling them
        apart would confirm the session exists. Falling back to unbounded here would
        hand that caller every gap on record, attached to a session they were just
        refused, and it would read as this session's loss.
        """
        repo = FakeRepository()
        repo.span = None
        repo.gap_rows = [
            _Gap(
                datetime(2026, 3, 10, 9, 0, tzinfo=UTC),
                datetime(2026, 3, 10, 9, 1, tzinfo=UTC),
                50,
            ),
        ]
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        resp = await handler.get_session_timeline(
            GetSessionTimelineRequest(session_id="s-1", scope=scope_for_company("co-9")),
        )

        assert resp.gaps == []
        assert repo.gap_calls == [], "asked the ledger about a session it was refused"

    @pytest.mark.asyncio
    async def test_control_a_clean_session_reports_no_gaps(self) -> None:
        repo = FakeRepository()
        repo.gap_rows = []
        handler = ReadPathHandler(repo)  # type: ignore[arg-type]

        resp = await handler.get_session_timeline(
            GetSessionTimelineRequest(session_id="s-1", scope=scope_every_company()),
        )

        assert resp.gaps == []
