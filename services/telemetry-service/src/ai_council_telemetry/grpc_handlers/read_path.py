"""Read-path handlers for telemetry-service.

Provides:
- ``ListActiveSessions`` — active (unclosed) agent sessions
- ``GetSessionTimeline`` — merged tool call + hook event timeline
- ``GetWorkflowFunnel`` — session workflow funnel analytics (phase 0.E)
- ``GetAbComparison`` — A/B cohort comparison with statistical test (phase 0.E)
- ``ListClosedSessionsWithoutOutcome`` — outcome orchestration (phase 0.D)
- ``FindFileEditsAfterSession`` — rework detection (phase 0.D)
- ``SelectSessionCitedFiles`` — provenance for knowledge entries (AM-10.1)
- ``CloseStaleSessions`` — sweeper for orphaned sessions (called via Temporal schedule)
"""
from __future__ import annotations

import hashlib
import logging
import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, time

import grpclib
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.telemetry.v1 import (
    AbCohortStats,
    AccessDay,
    ActiveSessionSummary,
    ArchiveOldPartitionsRequest,
    ArchiveOldPartitionsResponse,
    ClosedSessionSummary,
    CloseStaleSessionsRequest,
    CloseStaleSessionsResponse,
    FindFileEditsAfterSessionRequest,
    FindFileEditsAfterSessionResponse,
    FollowupPairRow,
    FunnelStep,
    GetAbComparisonRequest,
    GetAbComparisonResponse,
    GetCheckpointOutcomesRequest,
    GetCheckpointOutcomesResponse,
    GetSessionTimelineRequest,
    GetSessionTimelineResponse,
    GetSlowestToolsRequest,
    GetSlowestToolsResponse,
    GetToolUsageRequest,
    GetToolUsageResponse,
    GetWorkflowFunnelRequest,
    GetWorkflowFunnelResponse,
    KnowledgeAccessEntry,
    LinkClientSessionRequest,
    LinkClientSessionResponse,
    ListActiveSessionsRequest,
    ListActiveSessionsResponse,
    ListClosedSessionsWithoutOutcomeRequest,
    ListClosedSessionsWithoutOutcomeResponse,
    ListKnowledgeAccessRequest,
    ListKnowledgeAccessResponse,
    RollupKnowledgeAccessRequest,
    RollupKnowledgeAccessResponse,
    RollupSearchFollowupsRequest,
    RollupSearchFollowupsResponse,
    RunKindCount,
    SelectSessionCitedFilesRequest,
    SelectSessionCitedFilesResponse,
    SessionEventCount,
    SlowToolEntry,
    TimelineGap,
    ToolUsageRow,
    UnattributedCallCount,
)
from ai_council_proto.ai_council.telemetry.v1 import (
    TimelineEntry as ProtoTimelineEntry,
)
from ai_council_shared.mcp_config import RUN_KINDS, UNKNOWN_MARK
from ai_council_shared.tenant_scope import company_filter
from ai_council_shared.tools.profiles import load_profiles

from ai_council_telemetry.cited_files import select_cited_files
from ai_council_telemetry.clock import ClockSource
from ai_council_telemetry.config import settings
from ai_council_telemetry.grpc_handlers.converters import datetime_to_ts, resolve_event_time, ts_to_datetime
from ai_council_telemetry.storage.analytics_storage import NOT_RECORDED, CallMarkRow
from ai_council_telemetry.storage.ingest_storage import IngestGapRow, gap_overlaps
from ai_council_telemetry.storage.knowledge_access_read_storage import MAX_ACCESS_ROWS, KnowledgeAccessRow
from ai_council_telemetry.storage.repository import TelemetryRepository
from ai_council_telemetry.storage.rollup import RENDER_TIER_COLUMNS
from ai_council_telemetry.storage.search_quality_storage import FollowupPairAggregate, SearchQualityRow
from ai_council_telemetry.timeline_cursor import CursorMalformedError

logger = logging.getLogger(__name__)

# The funnel's steps: the name that goes on the wire, and the FunnelData field it counts.
#
# ONE structure, not a tuple of names beside a list of counts. The pair is the whole point:
# a name cannot be added without saying where its number comes from, and a number cannot be
# added without a name. The two-list form that stood here was joined by `zip(..., strict=False)`,
# which does not complain when they diverge — it silently truncates, so adding a seventh name
# and forgetting its count would drop a step from the funnel with nothing reporting it
# (AF-112). This is the shape AF-25/AF-26 settled on for the hook vocabulary, for the same
# reason: you cannot forget half when there are no halves.
#
# `sessions`, not `session_start`. Those are the same characters as the HookEvent value and a
# different concept, and the collision cost the literal gate a hand-maintained exemption. A
# gate matching a FORM can never tell a mention from a use, so the durable fix is to stop
# spelling it that way rather than to keep explaining that this one does not count. The UI has
# always displayed this step as "Sessions"; the wire name now says the same thing.
_FUNNEL_STEPS: tuple[tuple[str, str], ...] = (
    ("sessions", "total_sessions"),
    ("first_search", "with_search"),
    ("pre_edit_check", "with_pre_edit_check"),
    ("edit", "with_edit"),
    ("checklist", "with_checklist"),
    ("completed", "completed"),
)


#: Every value a tool-usage request may filter by: the kinds a spawner can declare, the mark of
#: a declared kind outside that set, and the rows that carry none.
_RUN_KIND_FILTER_VALUES: frozenset[str] = frozenset((*RUN_KINDS, UNKNOWN_MARK, NOT_RECORDED))


def _run_kind_selection(requested: list[str]) -> frozenset[str]:
    """The kinds of run a request asked for, or refuse the request in words.

    A value outside the set is refused rather than ignored: ignored, a misspelt kind would
    narrow to nothing and the page would read "no calls of that kind ran".
    """
    selection = frozenset(k.strip() for k in requested if k.strip())
    unknown = sorted(selection - _RUN_KIND_FILTER_VALUES)
    if unknown:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"unknown run kind(s) {', '.join(unknown)}; a filter takes "
            f"{', '.join(sorted(_RUN_KIND_FILTER_VALUES))}",
        )
    return selection


def _followups_withheld_because(project_id: str, run_kinds: frozenset[str]) -> str:
    """Why a tool-usage answer carries no follow-up numbers: ``project``, ``run_kind`` or "".

    Follow-up quality is company-and-day scoped, never project scoped: the pair it measures
    spans two calls in one SESSION, and a session may touch several projects. A project-filtered
    request therefore gets NO follow-up data and is told so, rather than company-wide numbers
    presented as the project's — or zeros, which would read as "measured, nothing found". The
    aggregate carries no kind of run either, so a request narrowed by kind is answered the same
    way: the distiller's follow-ups shown under "people" would be the very mix the filter exists
    to take apart.
    """
    if project_id:
        return "project"
    return "run_kind" if run_kinds else ""


def _tool_usage_row(
    name: str, agg: object | None, search_quality: dict[str, SearchQualityRow],
) -> ToolUsageRow:
    """One construction site for both the registered and the called-but-unregistered tools.

    There were two, and the quality counters (AM-2.1 / AM-7.2) made that a defect waiting to
    happen: adding a field to the roster branch and forgetting the called-but-unregistered branch
    would leave a whole class of tools reporting zeros that look measured. Same shape as every
    half-wired chain this program has hit — a second construction site is a second thing to
    remember.
    """
    last = getattr(agg, "last_called_at", None)
    quality = search_quality.get(name)
    return ToolUsageRow(
        tool_name=name,
        searches_eligible=getattr(quality, "eligible_searches", 0) or 0,
        searches_empty=getattr(quality, "empty_searches", 0) or 0,
        searches_unmeasurable=getattr(quality, "unmeasurable_searches", 0) or 0,
        followed_up=getattr(quality, "followed_up", 0) or 0,
        call_count=getattr(agg, "call_count", 0) or 0,
        last_called_at=last.isoformat() if last else "",
        measured_count=getattr(agg, "measured_count", 0) or 0,
        empty_count=getattr(agg, "empty_count", 0) or 0,
        degraded_count=getattr(agg, "degraded_count", 0) or 0,
        error_count=getattr(agg, "error_count", 0) or 0,
        raised_count=getattr(agg, "raised_count", 0) or 0,
        no_results_count=getattr(agg, "no_results_count", 0) or 0,
        results_measurable_count=getattr(agg, "results_measurable_count", 0) or 0,
    )


def _tool_rows(
    by_name: Mapping[str, object], search_quality: dict[str, SearchQualityRow],
) -> list[ToolUsageRow]:
    """Every tool the packaged profiles YAML declares (profile "all"), then the called-but-undeclared ones.

    A tool with zero calls in the window still appears — zero usage is a diagnostic signal for
    the adoption review, never a removal criterion (user decision #4) — and a renamed or removed
    tool that was still called still shows.

    What it does not see: a tool mcp-server's build extension registers (`mcp_server.extension`)
    is declared there, not in the YAML, so it is listed only once it was called in the window.
    """
    roster = sorted(load_profiles().resolve_tools_for_profile("all"))
    registered = set(roster)
    rows = [_tool_usage_row(name, by_name.get(name), search_quality) for name in roster]
    rows += [
        _tool_usage_row(name, agg, search_quality)
        for name, agg in sorted(by_name.items()) if name not in registered
    ]
    return rows


def _run_kind_counts(marks: Sequence[CallMarkRow]) -> list[RunKindCount]:
    """Calls per kind of run over the WHOLE window — the run filter's own counts, so they do not
    move when a kind is selected (base/scope facets)."""
    calls: dict[str, int] = {}
    for mark in marks:
        calls[mark.run_kind] = calls.get(mark.run_kind, 0) + mark.calls
    ordered = sorted(calls.items(), key=lambda kv: (-kv[1], kv[0]))
    return [RunKindCount(run_kind=kind, calls=count) for kind, count in ordered]


def _unattributed_causes(
    marks: Sequence[CallMarkRow], run_kinds: frozenset[str],
) -> list[UnattributedCallCount]:
    """The unattributed calls inside the selection, by (session source, run kind) — the pair
    names the repair: `absent` from a person's client is a missing bridge, from a job a launcher
    that named no run."""
    chosen = [m for m in marks if m.unattributed and (not run_kinds or m.run_kind in run_kinds)]
    chosen.sort(key=lambda m: (-m.unattributed, m.session_source, m.run_kind))
    return [
        UnattributedCallCount(session_source=m.session_source, run_kind=m.run_kind, calls=m.unattributed)
        for m in chosen
    ]


def _access_entry(row: KnowledgeAccessRow) -> KnowledgeAccessEntry:
    """One aggregate row as the wire carries it."""
    return KnowledgeAccessEntry(
        fqn=row.fqn,
        access_count=row.access_count,
        last_at=datetime_to_ts(row.last_at),
        days=[AccessDay(day=day.day.isoformat(), count=day.count) for day in row.days],
        # The two channels apart, and the client's account of the hook half. `access_count` above stays
        # their SUM: a reader that only wants the total must not have to add three numbers and get it wrong.
        tool_count=row.tool_count,
        hook_count=row.hook_count,
        # The part of `hook_count` no client could have accounted for, carried so the reader's residual can
        # mean "a report was owed and did not come" instead of standing for two different facts.
        unreportable_hook_count=row.unreportable_hook_count,
        silent_client_hook_count=row.silent_client_hook_count,
        # Spread from the registry rather than listed. A fifth tier then crosses this hop by existing, which
        # is the whole reason `RENDER_TIER_COLUMNS` is a mapping and not four assignments — this line is
        # exactly where a hand-listed tier would be forgotten.
        **{column: row.render.get(tier, 0) for tier, column in RENDER_TIER_COLUMNS.items()},
    )


def _assign_cohort(experiment_id: str, session_id: str) -> str:
    """Deterministically assign a session to cohort A or B.

    Uses blake2b hash of ``experiment_id:session_id`` — the first byte
    mod 2 determines the cohort. This is stable and evenly distributed.
    """
    digest = hashlib.blake2b(
        f"{experiment_id}:{session_id}".encode(),
        digest_size=1,
    ).digest()
    return "A" if digest[0] % 2 == 0 else "B"


def _compute_cohort_stats(values: list[float], cohort_name: str) -> AbCohortStats:
    """Compute descriptive statistics for a cohort."""
    n = len(values)
    if n == 0:
        return AbCohortStats(cohort=cohort_name, n=0)

    mean = statistics.mean(values)
    median = statistics.median(values)

    # Simple CI using +-1.96*SE (normal approx); 0-width for n=1
    if n > 1:
        se = statistics.stdev(values) / (n ** 0.5)
        ci_low = mean - 1.96 * se
        ci_high = mean + 1.96 * se
    else:
        ci_low = mean
        ci_high = mean

    return AbCohortStats(
        cohort=cohort_name,
        n=n,
        mean=mean,
        median=median,
        ci_low=ci_low,
        ci_high=ci_high,
    )


def _normal_cdf(x: float) -> float:
    """Approximate the standard normal CDF using math.erf."""
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _simplified_mann_whitney(
    a: list[float],
    b: list[float],
) -> tuple[float, float]:
    """Simplified rank-based U-test without scipy.

    Computes the Mann-Whitney U statistic and approximates the p-value
    using the normal approximation (valid for n >= 8 in each group).
    Returns (U, p_value).
    """
    combined = [(v, "a") for v in a] + [(v, "b") for v in b]
    combined.sort(key=lambda x: x[0])

    # Assign ranks (handle ties by averaging)
    ranks: dict[int, float] = {}
    i = 0
    while i < len(combined):
        j = i + 1
        while j < len(combined) and combined[j][0] == combined[i][0]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[k] = avg_rank
        i = j

    # Sum ranks for group A
    r_a = sum(ranks[idx] for idx, (_, group) in enumerate(combined) if group == "a")

    n_a = len(a)
    n_b = len(b)
    u_a = r_a - n_a * (n_a + 1) / 2

    # Normal approximation
    mu = n_a * n_b / 2
    sigma = math.sqrt(n_a * n_b * (n_a + n_b + 1) / 12)

    if sigma == 0:
        return u_a, 1.0

    z = abs(u_a - mu) / sigma

    # Two-tailed p-value approximation
    p_value = 2 * (1 - _normal_cdf(z))
    return u_a, max(0.0, min(1.0, p_value))


#: The window `get_slowest_tools` reports over, in days. Declared once because the
#: coverage figure beside the list MUST be asked over the same period — two literals
#: are two windows, and they drift silently in the direction that under-reports loss.
_SLOWEST_TOOLS_WINDOW_DAYS = 1


class ReadPathHandler:
    """Read-path handlers for telemetry analytics."""

    def __init__(self, repository: TelemetryRepository) -> None:
        self._repository = repository

    # ------------------------------------------------------------------
    # Live view (phase 0.B)
    # ------------------------------------------------------------------

    async def list_active_sessions(
        self,
        request: ListActiveSessionsRequest,
    ) -> ListActiveSessionsResponse:
        """List the sessions still open, with per-session call and latency figures.

        COVERAGE: shown — `dropped_events` rides on every row, and it is that row's
        OWN figure. `tool_calls_so_far` and the p50/p95/max latencies are computed
        from the raw rows of one session, so a lost event lowers that count and moves
        those percentiles; a company-wide total would be the wrong shape here, marking
        every row on a busy tenant alike including sessions that ran nowhere near the
        loss. What fits is whether the session's own span overlaps a recorded gap.

        The ledger is read ONCE for the whole page and each session intersected in
        Python. `IngestGap` is a handful of rows a year by construction, while a page
        holds up to 200 sessions, so per-row queries would cost 200 round trips for an
        answer one already contains. The intersection uses `gap_overlaps`, the same
        predicate `gaps_overlapping` applies in SQL — one question, one definition
        (AF-371).
        """
        company_id = company_filter(request.scope)
        pagination = request.pagination
        page = max(1, pagination.page if pagination and pagination.page else 1)
        page_size = 50
        if pagination and pagination.page_size:
            page_size = max(1, min(pagination.page_size, 200))
        offset = (page - 1) * page_size

        sessions = await self._repository.list_active_sessions(
            project_id=request.project_id or None,
            company_id=company_id,
            offset=offset,
            limit=page_size,
        )

        # One read covering every span on this page, then each row placed against it.
        # The bounds are the page's own extremes rather than "the last N days": a page
        # of long-running sessions may reach back further than any window a caller
        # would think to name, and a gap outside the asked range is a gap nobody is
        # told about.
        gaps: list[IngestGapRow] = []
        if sessions:
            gaps = await self._repository.gaps_overlapping(
                company_id=company_id,
                start=min(s.started_at for s in sessions),
                end=max(s.last_activity_at for s in sessions),
            )

        summaries = [
            ActiveSessionSummary(
                session_id=s.session_id,
                project_id=s.project_id or "",
                user_id=s.user_id or "",
                client_name=s.client_name or "",
                user_name=s.user_name or "",
                started_at=datetime_to_ts(s.started_at),
                last_activity_at=datetime_to_ts(s.last_activity_at),
                tool_calls_so_far=s.tool_calls_so_far,
                edited_files_count=s.edited_files_count,
                latency_p50_ms=s.latency_p50_ms,
                latency_p95_ms=s.latency_p95_ms,
                latency_max_ms=s.latency_max_ms,
                dropped_events=sum(
                    g.event_count
                    for g in gaps
                    if gap_overlaps(g, start=s.started_at, end=s.last_activity_at)
                ),
            )
            for s in sessions
        ]

        return ListActiveSessionsResponse(
            sessions=summaries,
            pagination=PaginatedResponse(
                total=len(summaries),
                page=page,
                page_size=page_size,
            ),
        )

    async def get_session_timeline(
        self,
        request: GetSessionTimelineRequest,
    ) -> GetSessionTimelineResponse:
        """One PAGE of the ordered trail of a session, drilled into from the sessions list.

        COVERAGE: shown — as `gaps`, and as INTERVALS rather than a total. This is
        the surface where loss is least visible, because the reader is looking AT the
        events rather than at a number over them: a missing row is not a smaller
        figure, it is a hole in a sequence, and a sequence with a hole reads exactly
        like a session that paused. A number in a corner cannot say WHERE it paused.

        `gaps` is deliberately NOT folded into `entries`. Everything walking that list
        counts things that HAPPENED; a gap put among them would be counted as an event
        by every such reader — the same inversion this field exists to prevent,
        arrived at from the other side.

        The gaps asked for are those overlapping THIS PAGE's window, and the window's open
        end is the session's own span: a page at the end of the feed reaches to the session's
        last moment, so a gap AFTER the final row is still drawn, and a page at the start
        reaches back to its first. An intersection, never a containment — containment drops
        exactly the gap that straddles the edge, which is the one a reader at that edge needs
        (AF-371). The span comes from `session_span`, not from the rows just fetched: a session
        whose opening calls were dropped has a timeline starting AFTER the loss, and a session
        that lost everything has no rows to derive bounds from at all.

        A cursor that cannot be read is INVALID_ARGUMENT, not a silent fall back to the newest
        page: that answer looks exactly like the right one to a reader paging backwards.
        """
        company_id = company_filter(request.scope)
        try:
            page = await self._repository.get_session_timeline(
                request.session_id,
                company_id=company_id,
                limit=request.limit or None,
                before=request.before or None,
                after=request.after or None,
            )
        except CursorMalformedError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, str(exc),
            ) from exc
        proto_entries = [
            ProtoTimelineEntry(
                at=datetime_to_ts(e.at),
                kind=e.kind,
                label=e.label,
                duration_ms=e.duration_ms,
                success=e.success,
                attributes=e.attributes,
                # Declared on this hop too: the row's own answer to "which of these are
                # addresses", dropped here, would put the reader back to guessing from a list.
                address_keys=list(e.address_keys),
                # And its place in the order, which is what the next page is asked by.
                cursor=e.cursor,
            )
            for e in page.entries
        ]
        span = await self._repository.session_span(
            request.session_id, company_id=company_id,
        )
        proto_gaps: list[TimelineGap] = []
        if span is not None and page.entries:
            span_start, span_end = span
            # The page's own window, opened to the session's edge on whichever side this page
            # reaches. `older_cursor` empty means this page starts the session; `newer_cursor`
            # empty means it ends it.
            window_start = span_start if not page.older_cursor else page.entries[0].at
            window_end = span_end if not page.newer_cursor else page.entries[-1].at
            proto_gaps = [
                TimelineGap(
                    first_at=datetime_to_ts(g.first_at),
                    last_at=datetime_to_ts(g.last_at),
                    event_count=g.event_count,
                    reason=g.reason,
                )
                for g in await self._repository.gaps_overlapping(
                    company_id=company_id, start=window_start, end=window_end,
                )
            ]
        elif span is not None:
            # No rows on this page: either the session has none, or a poll found nothing new.
            # The session's own span is then the only window there is, and a gap inside it is
            # the only thing a reader could be shown — a feed that lost EVERY row is exactly
            # the case where saying nothing would read as a quiet session.
            span_start, span_end = span
            proto_gaps = [
                TimelineGap(
                    first_at=datetime_to_ts(g.first_at),
                    last_at=datetime_to_ts(g.last_at),
                    event_count=g.event_count,
                    reason=g.reason,
                )
                for g in await self._repository.gaps_overlapping(
                    company_id=company_id, start=span_start, end=span_end,
                )
            ] if not request.after else []

        return GetSessionTimelineResponse(
            session_id=request.session_id,
            entries=proto_entries,
            gaps=proto_gaps,
            older_cursor=page.older_cursor,
            newer_cursor=page.newer_cursor,
            total_entries=page.total,
        )

    # ------------------------------------------------------------------
    # Analytics (phase 0.E)
    # ------------------------------------------------------------------

    async def get_workflow_funnel(
        self,
        request: GetWorkflowFunnelRequest,
    ) -> GetWorkflowFunnelResponse:
        """Compute and return a workflow funnel.

        COVERAGE: shown — `dropped_events` rides on the response, and it is NOT the
        trailing-window figure `get_tool_usage` carries. Every step count is a count
        of sessions that reached it, so a lost event removes a session from a step it
        did reach and every conversion under-reports; the range that matters is the
        one this request asked for, which is routinely open at one end. So the gap
        ledger's own `first_at`/`last_at` are asked for an OVERLAP with exactly these
        bounds (`count_dropped_events_in_range`), and an omitted bound travels as
        unbounded rather than being filled in with "now" — substituting a timestamp
        would quietly drop the gaps nearest the edge (AF-371).

        The figures reach screens only. A weekly report once froze them into knowledge
        entries, where a number outlives its query and is cited with no way back to its
        window; it was removed 2026-09-22 (its entries belonged to no project), so a new
        reader that STORES these counts has to carry the coverage into what it stores.
        """
        from_ts = ts_to_datetime(request.from_) if request.from_ and request.from_.seconds else None
        to_ts = ts_to_datetime(request.to) if request.to and request.to.seconds else None

        company_id = company_filter(request.scope)
        funnel = await self._repository.get_workflow_funnel(
            project_id=request.project_id or None,
            company_id=company_id,
            from_ts=from_ts,
            to_ts=to_ts,
            experiment_id=request.experiment_id or None,
            cohort=request.cohort or None,
        )

        # Build ordered step counts.
        # Note: steps are NOT necessarily monotonically decreasing. A session
        # may use reflection tools without having done an edit, so
        # conversion_from_previous can exceed 1.0. This is by design — each
        # stage independently counts sessions containing that tool category.
        counts = [getattr(funnel, field) for _, field in _FUNNEL_STEPS]

        steps: list[FunnelStep] = []
        for i, ((name, _field), count) in enumerate(
            zip(_FUNNEL_STEPS, counts, strict=True),
        ):
            if i == 0:
                conversion = 1.0 if count > 0 else 0.0
            else:
                prev = counts[i - 1]
                conversion = count / prev if prev > 0 else 0.0
            steps.append(
                FunnelStep(
                    name=name,
                    reached_count=count,
                    conversion_from_previous=conversion,
                ),
            )

        # Asked over THIS request's range, and both bounds travel exactly as they
        # arrived: `None` means unbounded on that side, never "now".
        dropped_events = await self._repository.count_dropped_events_in_range(
            company_id=company_id,
            start=from_ts,
            end=to_ts,
        )

        return GetWorkflowFunnelResponse(
            total_sessions=funnel.total_sessions,
            steps=steps,
            dropped_events=dropped_events,
        )

    async def get_ab_comparison(
        self,
        request: GetAbComparisonRequest,
    ) -> GetAbComparisonResponse:
        """Compute A/B cohort comparison for a given experiment and metric."""
        company_id = company_filter(request.scope)
        from_ts = ts_to_datetime(request.from_) if request.from_ and request.from_.seconds else None
        to_ts = ts_to_datetime(request.to) if request.to and request.to.seconds else None

        rows = await self._repository.get_ab_comparison_data(
            experiment_id=request.experiment_id,
            metric_name=request.metric_name,
            from_ts=from_ts,
            to_ts=to_ts,
            company_id=company_id,
        )

        # Split into cohorts using deterministic blake2b assignment
        cohorts: dict[str, list[float]] = defaultdict(list)
        for row in rows:
            cohort = _assign_cohort(request.experiment_id, row.session_id)
            cohorts[cohort].append(row.metric_value)

        a_values = cohorts.get("A", [])
        b_values = cohorts.get("B", [])

        cohort_a = _compute_cohort_stats(a_values, "A")
        cohort_b = _compute_cohort_stats(b_values, "B")

        # Statistical test — Mann-Whitney U
        test_statistic = 0.0
        p_value = 1.0
        is_significant = False
        test_method = "mann_whitney_u"

        if len(a_values) > 0 and len(b_values) > 0:
            # Always the pure-Python test: the service's image installs no scipy, so a scipy branch
            # would run only where another workspace package happened to install it.
            test_statistic, p_value = _simplified_mann_whitney(a_values, b_values)
            is_significant = p_value < 0.05

        return GetAbComparisonResponse(
            experiment_id=request.experiment_id,
            metric_name=request.metric_name,
            cohort_a=cohort_a,
            cohort_b=cohort_b,
            test_statistic=test_statistic,
            p_value=p_value,
            is_significant=is_significant,
            test_method=test_method,
        )

    async def close_stale_sessions(
        self,
        request: CloseStaleSessionsRequest,
    ) -> CloseStaleSessionsResponse:
        """Maintenance: close ``agent_session`` rows past the inactivity cutoff.

        Defense-in-depth against orphans the SessionEnd hook missed
        (mcp-server crash, hook delivery failure, headless client).
        Default inactivity window is 60 minutes — far longer than the
        in-memory mcp-server timeout (30 min) so we don't race against
        the primary closure path.
        """
        minutes = request.inactivity_minutes if request.inactivity_minutes > 0 else 60
        closed = await self._repository.close_stale_sessions(
            inactivity_minutes=minutes,
            at=datetime.now(UTC),
        )
        if closed:
            logger.info(
                "CloseStaleSessions swept %d orphaned agent_session row(s)", closed,
            )
        return CloseStaleSessionsResponse(closed_count=closed)

    async def list_knowledge_access(
        self,
        request: ListKnowledgeAccessRequest,
    ) -> ListKnowledgeAccessResponse:
        """Which knowledge entries agents actually read, from the daily aggregate.

        COVERAGE: shown — as `days_with_lost_events`, a SECOND figure beside
        `frozen_days`, because the two answer different losses on the same data.
        This is the surface that made that distinction visible: it already carried a
        marker, and carrying one is what made the other loss invisible. `frozen_days`
        says the raw behind these days was erased; an event the dispatcher never
        delivered was never in the raw day either, so the reconciler counted less than
        happened and the first marker stays silent. **A surface can carry a coverage
        figure and still be blind to another loss on the same data** — which is
        exactly how a marker turns into reassurance.

        The new figure is DAYS, not events, and that is the only computable answer:
        `ingest_gap` records how many events were lost and never what KIND, so the
        number of missing knowledge reads cannot be derived from it. Reporting the
        event count would put a number next to knowledge reads that is not a count of
        knowledge reads.

        This one is also the reason the seam grew a second hop: the rows come from
        `KnowledgeAccessDay`, reconciled FROM `mcp_tool_call`, so the walk that
        looked for a direct SELECT never saw this surface at all. Found by session
        `ai-council-c0` from the reader side, starting at the panel (AF-371).

        Telemetry holds no titles and must not: the caller rejoins the hashed
        identifier to a title by hashing candidates out of the graph (AM-2.2).
        """
        # `limit=0` means "every entry the filters allow", and the repository is what
        # says so — one definition rather than a translation on each side, because the
        # two sides disagreeing about this value is the whole of AF-24.
        company_id = company_filter(request.scope)
        report = await self._repository.list_knowledge_access(
            company_id=company_id,
            project_id=request.project_id,
            limit=request.limit,
            include_days=request.include_days, window_days=request.window_days or None,  # 0: lifetime (KR-9)
        )
        rows = report.rows
        if len(rows) == MAX_ACCESS_ROWS:
            # A truncated report that reads as complete is worse than a smaller one.
            logger.warning(
                "knowledge-access read hit the %d-row cap; the report is partial",
                MAX_ACCESS_ROWS,
            )
        response = ListKnowledgeAccessResponse(
            entries=[_access_entry(row) for row in rows],
            frozen_days=report.frozen_days,
            days_with_lost_events=report.days_with_lost_events,
            # What `entries` leaves out — every other kind of address — counted over the whole read (KR-50).
            not_knowledge_count=report.not_knowledge_count,
            not_knowledge_access_count=report.not_knowledge_access_count,
        )
        if report.collecting_since is not None:
            # Left unset when the aggregate has never reconciled a day: an absent
            # answer and "since the epoch" are not the same claim about coverage.
            response.collecting_since = datetime_to_ts(
                datetime.combine(report.collecting_since, time.min, tzinfo=UTC),
            )
        if report.reports_since is not None:
            # Same discipline, a different question: unset means no client has EVER
            # reported here, which the reader cannot reconstruct from `entries` — an
            # installation whose reporting channel never worked and one whose
            # deliveries all predate the first report produce identical rows.
            response.reports_since = datetime_to_ts(
                datetime.combine(report.reports_since, time.min, tzinfo=UTC),
            )
        return response

    async def rollup_knowledge_access(
        self,
        request: RollupKnowledgeAccessRequest,
    ) -> RollupKnowledgeAccessResponse:
        """Reconcile the knowledge-access aggregate for the days that are due.

        COVERAGE: n/a — this reports its own work (days reconciled, entries touched)
        over whatever rows exist. An event that never arrived is not a row, so there
        was nothing to reconcile and nothing here is distorted by its absence. The
        coverage question belongs to the READ side (`list_knowledge_access`), where a
        person sees the number rather than the pass that produced it.
        """
        """Maintenance: reconcile the access aggregate with the raw events present.

        Idempotent by construction rather than by cursor arithmetic: a day whose raw
        fingerprint changed is recomputed and its rows replaced, so a retried or
        overlapping run writes the same numbers instead of doubling them (ADR-066).
        """
        horizon = request.horizon_days if request.horizon_days > 0 else 0
        summary = await self._repository.rollup_knowledge_access(
            **({"horizon_days": horizon} if horizon else {}),
        )
        if summary["days_reconciled"]:
            logger.info(
                "knowledge_access rollup: %d day(s), %d event(s) → %d entr(ies)",
                summary["days_reconciled"], summary["events_read"],
                summary["entries_touched"],
            )
        return RollupKnowledgeAccessResponse(
            events_read=summary["events_read"],
            entries_touched=summary["entries_touched"],
            days_reconciled=summary["days_reconciled"],
            days_verified=summary["days_verified"],
            days_frozen_no_raw=summary["days_frozen_no_raw"],
            days_below_horizon=summary["days_below_horizon"],
        )

    async def rollup_search_followups(
        self,
        request: RollupSearchFollowupsRequest,
    ) -> RollupSearchFollowupsResponse:
        """Reconcile the search-followup aggregate for the days that are due.

        COVERAGE: n/a — same reason as its knowledge-access twin: it reports the pass,
        not a measurement over tool calls that anybody reads as a fact about the
        product.
        """
        """Maintenance: reconcile the daily search-quality aggregate (AM-4.1 / AF-5).

        Idempotent because it RECOMPUTES a day and replaces its rows, not because of
        any bookkeeping it has to get right. A re-run over the same days writes the
        same numbers; a skipped run is made up by the next one.

        ``days_reconciled`` settling high in steady state is the symptom to watch: it
        means some day is failing to record a ledger row and is being revisited
        forever. ``days_verified`` is expected to be non-zero on every pass — that is
        the audit slice, not a problem.
        """
        horizon_days = request.horizon_days if request.horizon_days > 0 else 400
        summary = await self._repository.rollup_search_followups(
            horizon_days=horizon_days,
        )
        logger.info(
            "search-followup rollup: days=%d verified=%d pairs=%d eligible=%d "
            "empty=%d unmeasurable=%d",
            summary["days_reconciled"], summary["days_verified"], summary["pairs"],
            summary["eligible"], summary["empty"], summary["unmeasurable"],
        )
        return RollupSearchFollowupsResponse(
            days_reconciled=summary["days_reconciled"],
            pairs=summary["pairs"],
            eligible=summary["eligible"],
            empty=summary["empty"],
            unmeasurable=summary["unmeasurable"],
            days_verified=summary["days_verified"],
            days_frozen_no_raw=summary["days_frozen_no_raw"],
            days_below_horizon=summary["days_below_horizon"],
        )

    async def archive_old_partitions(
        self,
        request: ArchiveOldPartitionsRequest,
    ) -> ArchiveOldPartitionsResponse:
        """Maintenance: retention for the raw partitioned tables (AF-95).

        Announced by migration 001 and never written, so nothing has ever removed a
        partition — while `knowledge_access_daily` exists precisely *because* "the
        source is destroyed on a schedule". This does not introduce that premise; it
        finally makes it true.

        A window shorter than the reconcile horizon is widened by the repository
        rather than obeyed. Retention taking days the aggregates may still recompute
        would convert "current" into "frozen" with nothing to say it happened.

        `partitions_refused` counts what the pass deliberately left alone — a
        partition it cannot drop stops itself, not its neighbours (AF-193). It is on
        the response because `partitions_archived = 0` cannot tell "nothing was due"
        apart from "everything due was refused".
        """
        months = (
            request.retention_months
            if request.retention_months > 0
            else settings.retention_months
        )
        summary = await self._repository.archive_old_partitions(
            retention_months=months,
        )
        return ArchiveOldPartitionsResponse(
            partitions_archived=summary["partitions_archived"],
            rows_dropped=summary["rows_dropped"],
            retention_months=summary["retention_months"],
            partitions_refused=summary["partitions_refused"],
        )

    async def get_slowest_tools(
        self,
        request: GetSlowestToolsRequest,
    ) -> GetSlowestToolsResponse:
        """Top-N slowest MCP tools by p95 latency over the last 24h.

        Tools with fewer than 5 calls in the window are excluded as noise.
        ``limit`` defaults to 5 and is capped at 20 to keep payloads small.

        COVERAGE: shown — `dropped_events` rides on the response over the SAME 24h
        window, and the panel renders it.

        Lost events do not merely shrink a sample here: they can push a tool under
        the five-call floor and REMOVE it from the answer, so the list reads as
        "these are the slowest" with the slow tool that lost four calls simply
        absent.

        That failure mode is what decides where the figure goes, and it was the
        open half of AF-191. **A vanished row cannot carry its own marker**, so a
        per-row badge would appear on exactly the tools that are fine and be
        missing from the one that is not. The figure therefore belongs to the
        panel, which is the thing that is incomplete.

        The window is asked as `window_days=1` rather than left at the 30-day
        default: this list is fixed at 24h, and a figure over a wider period would
        be a real number about another population with nothing on the panel saying
        so.
        """
        limit = request.limit if 0 < request.limit <= 20 else 5
        company_id = company_filter(request.scope)
        rows = await self._repository.get_slowest_tools(
            project_id=request.project_id or None,
            company_id=company_id,
            limit=limit,
        )
        # Same window as the list above, and the same tenant: the coverage question
        # has to be asked over the population the answer was drawn from, or it
        # describes a different set while looking like it describes this one.
        dropped_events = await self._repository.count_dropped_events(
            company_id=company_id,
            window_days=_SLOWEST_TOOLS_WINDOW_DAYS,
        )
        return GetSlowestToolsResponse(
            tools=[
                SlowToolEntry(
                    tool_name=r.tool_name,
                    latency_p95_ms=r.latency_p95_ms,
                    call_count=r.call_count,
                )
                for r in rows
            ],
            dropped_events=dropped_events,
        )

    async def get_checkpoint_outcomes(
        self,
        request: GetCheckpointOutcomesRequest,
    ) -> GetCheckpointOutcomesResponse:
        """How often the completion checkpoint reached the agent, and how often it did not.

        Both counts travel; the RATE is the reader's to compute, and with a zero sum there is
        no rate to compute — the panel renders an em dash rather than 0 % (`A metric that cannot
        be computed says so, and never reports zero`).

        COVERAGE: this reads `client_hook_event`, which the hook posts inline from `Stop`. An
        event the hook could not post (no token, no project, the gateway down) is in neither
        count, so a deployment where the POST itself fails looks like a quiet period. Said here
        because it is the one thing these two numbers cannot see about themselves.
        """
        company_id = company_filter(request.scope)
        window_days = request.window_days if request.window_days > 0 else 30
        counts = await self._repository.count_checkpoint_outcomes(
            company_id=company_id, window_days=window_days,
        )
        return GetCheckpointOutcomesResponse(
            delivered=counts.get("delivered", 0),
            missed=counts.get("missed", 0),
            window_days=window_days,
        )

    async def get_tool_usage(
        self,
        request: GetToolUsageRequest,
    ) -> GetToolUsageResponse:
        """Per-tool usage over a window, including never-called tools (A4).

        The roster comes from the shared tool-profiles registry (profile
        "all"), so a tool with zero calls in the window still appears —
        zero usage is a diagnostic signal for the adoption review, never a
        removal criterion (user decision #4).

        COVERAGE: shown — `dropped_events` rides on the response and the panel renders
        it, so a window that lost events cannot read as a quiet window. This is the
        only surface over `mcp_tool_call` that carries the figure; the others say why
        they do not (AF-191).
        """
        company_id = company_filter(request.scope)
        window_days = request.window_days if request.window_days > 0 else 30
        run_kinds = _run_kind_selection(request.run_kinds)
        rows = await self._repository.get_tool_usage(
            project_id=request.project_id or None,
            company_id=company_id,
            window_days=window_days,
            run_kinds=run_kinds,
        )
        by_name = {r.tool_name: r for r in rows}

        followups_withheld_because = _followups_withheld_because(request.project_id, run_kinds)
        followups_included = not followups_withheld_because
        search_quality: dict[str, SearchQualityRow] = {}
        pairs: list[FollowupPairAggregate] = []
        # Zero when follow-ups were not computed for this request, and that is the
        # honest value: the aggregate was not read, so nothing is known about how much
        # of it is frozen. `followups_included` already tells the reader which case
        # they are in (AF-192).
        search_quality_frozen_days = 0
        if followups_included:
            search_quality, pairs, search_quality_frozen_days = await self._repository.get_search_quality(
                company_id=company_id,
                window_days=window_days,
            )

        tools = _tool_rows(by_name, search_quality)
        # What never arrived, over the same window and tenant (AF-94). Queried rather
        # than summed from the rows above for the reason the table exists: these events
        # have no rows. Reading the number here, beside the counts it qualifies, is
        # what keeps "412 calls" from being indistinguishable from "412 of the 900
        # that happened".
        dropped_events = await self._repository.count_dropped_events(
            company_id=company_id,
            window_days=window_days,
        )
        # Which clock stamped the hook events of this window (AF-194). Beside the
        # counts it qualifies for the same reason `dropped_events` is: a duration
        # computed from a receipt-stamped row measures our own scheduling, and
        # nothing else on this page would say so.
        clocks = await self._repository.hook_clocks.count_sources(
            company_id=company_id, window_days=window_days,
        )
        senders = await self._repository.hook_clocks.receipt_senders(
            company_id=company_id, window_days=window_days,
        )
        # Who ran these calls, and why the unnamed ones are unnamed (migration 024). One
        # grouping, read unnarrowed: the per-kind counts are the filter's own and must not
        # move with it, while the causes are narrowed here to the kinds asked for.
        marks = await self._repository.get_call_marks(
            project_id=request.project_id or None,
            company_id=company_id,
            window_days=window_days,
        )

        # Summed from the rows the aggregate already produced, not re-queried:
        # a second count over the same window is a second thing that can drift.
        return GetToolUsageResponse(
            tools=tools,
            window_days=window_days,
            followups_included=followups_included,
            followups_withheld_because=followups_withheld_because,
            run_kind_counts=_run_kind_counts(marks),
            unattributed_by_cause=_unattributed_causes(marks, run_kinds),
            dropped_events=dropped_events,
            search_quality_frozen_days=search_quality_frozen_days,
            hook_events_client_clock=clocks[ClockSource.CLIENT],
            hook_events_receipt_clock=clocks[ClockSource.RECEIPT],
            hook_events_unstamped_clock=clocks["unstamped"],
            receipt_clock_sessions=[
                SessionEventCount(session_id=sid, events=events) for sid, events in senders.sessions
            ],
            receipt_clock_session_count=senders.total,
            unattributed_calls=sum(
                getattr(agg, "unattributed_count", 0) or 0
                for agg in by_name.values()
            ),
            total_calls=sum(
                getattr(agg, "call_count", 0) or 0 for agg in by_name.values()
            ),
            followup_pairs=[
                FollowupPairRow(
                    first_tool=p.first_tool,
                    second_tool=p.second_tool,
                    followups=p.followups,
                    disjoint_true=p.disjoint_true,
                    disjoint_false=p.disjoint_false,
                    disjoint_unknown=p.disjoint_unknown,
                )
                for p in pairs
            ],
        )

    # ------------------------------------------------------------------
    # Outcome orchestration (phase 0.D)
    # ------------------------------------------------------------------

    async def list_closed_sessions_without_outcome(
        self,
        request: ListClosedSessionsWithoutOutcomeRequest,
    ) -> ListClosedSessionsWithoutOutcomeResponse:
        max_sessions = request.max_sessions if request.max_sessions > 0 else 50
        sessions = await self._repository.find_sessions_needing_outcome(
            max_sessions=max_sessions,
        )
        summaries = [
            ClosedSessionSummary(
                session_id=s.session_id,
                project_id=s.project_id or "",
                user_id=s.user_id or "",
                started_at=datetime_to_ts(s.started_at),
                ended_at=datetime_to_ts(s.ended_at),
                last_activity_at=datetime_to_ts(s.last_activity_at),
                edited_files=list(s.edited_files),
            )
            for s in sessions
        ]
        return ListClosedSessionsWithoutOutcomeResponse(sessions=summaries)

    async def find_file_edits_after_session(
        self,
        request: FindFileEditsAfterSessionRequest,
    ) -> FindFileEditsAfterSessionResponse:
        # Refused rather than defaulted (AF-93). Both ends of this window come from an
        # orchestrator workflow that knows the session it is asking about; an absent one
        # is our own bug, and substituting "now" would answer a question about a
        # different window while looking like a result.
        after = ts_to_datetime(request.after)
        before = ts_to_datetime(request.before)
        if after is None or before is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "after and before are required: a rework window with an open end "
                "would be answered over the wrong period",
            )
        files_touched = await self._repository.find_file_edits_after_session(
            file_paths=list(request.file_paths),
            after=after,
            before=before,
            exclude_session_id=request.exclude_session_id,
        )
        return FindFileEditsAfterSessionResponse(files_touched=files_touched)

    async def select_session_cited_files(
        self,
        request: SelectSessionCitedFilesRequest,
    ) -> SelectSessionCitedFilesResponse:
        """Which files a session worked on, reduced to what a knowledge entry should cite.

        Deliberately NOT using ``ts_to_datetime`` for ``since``: that helper maps an absent
        timestamp to *now*, which here would mean an empty window — the exact silent-default
        trap that kept the freshness RPC dead for weeks. An unset ``since`` must mean "since
        the session started", so the zero value is detected and passed on as ``None``.
        """
        since = (
            None
            if request.since is None
            or (request.since.seconds == 0 and request.since.nanos == 0)
            else ts_to_datetime(request.since)
        )
        before = (
            None
            if request.before is None
            or (request.before.seconds == 0 and request.before.nanos == 0)
            else ts_to_datetime(request.before)
        )
        edited, read = await self._repository.session_file_activity(
            session_id=request.session_id,
            since=since,
            before=before,
        )
        cited, source = select_cited_files(edited, read, limit=request.limit)
        return SelectSessionCitedFilesResponse(
            cited_files=cited,
            source=source,
            edited_available=len(edited),
            read_available=len(read),
        )

    async def link_client_session(
        self,
        request: LinkClientSessionRequest,
    ) -> LinkClientSessionResponse:
        """Tie a client (hook) session to its MCP transport session, or refuse and say why.

        The receipt clock is right here, unlike in `select_session_cited_files`: an absent
        `observed_at` genuinely means "now", because the caller invokes this the moment it
        sees the tool return. Said with `resolve_event_time` rather than by letting a
        converter substitute silently — the substitution is the decision, so it is written
        down (AF-93).

        COVERAGE: shown — and not as a count: this surface turns rows into a
        DECISION, so its coverage signal is a REFUSAL. `decide_link` refuses when more
        than one MCP session called the tool inside the window, so a lost event can
        remove the second candidate and turn an ambiguous window into a unique one:
        the refusal that should have fired would write a link instead. That is the
        single direction `knowledge/decision/f3662942…` says this mechanism must never
        loosen, and it loosened by data loss rather than by code.

        Closed 2026-08-26 (AF-371): the repository asks whether a known ingest gap
        overlaps the link window and passes it to `decide_link`, which refuses and says
        so in `reason` — the field this response already carries to the caller. An empty
        window under a gap keeps its refusal and changes its WORDS: "nothing observed" is
        a claim about the world, and under a gap it is one we cannot make.

        `gap_in_window` has no default, deliberately. The permissive value is the one
        that loosens this mechanism, and a caller who has not thought about coverage
        must not receive it by forgetting an argument.
        """
        linked, mcp_session_id, reason = await self._repository.link_client_session(
            client_session_id=request.client_session_id,
            tool_name=request.tool_name,
            observed_at=resolve_event_time(request.observed_at).at,
        )
        if not linked:
            # Logged rather than silent: an ambiguous window is the expected refusal, and
            # someone wondering why the dashboard is still split needs to find this line.
            logger.info(
                "session link refused for %s (%s): %s",
                request.client_session_id, request.tool_name, reason,
            )
        return LinkClientSessionResponse(
            linked=linked, mcp_session_id=mcp_session_id, reason=reason,
        )
