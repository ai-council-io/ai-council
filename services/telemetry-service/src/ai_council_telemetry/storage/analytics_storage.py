"""The analytics reads over a window's tool calls and sessions: the adoption funnel, per-tool usage
and answer quality, the run-kind marks, the slowest tools, the A/B cohorts and the completion
checkpoints.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ai_council_shared.hook_events import HookEvent
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from sqlalchemy import (
    and_,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement, Label

from ai_council_telemetry.storage.models import (
    AgentSession,
    ClientHookEvent,
    McpToolCall,
    SessionOutcome,
)


@dataclass(frozen=True)
class SlowToolRow:
    """A single tool's latency aggregate for the slowest-tools widget."""

    tool_name: str
    latency_p95_ms: int
    call_count: int


@dataclass(frozen=True)
class ToolUsageRow:
    """Per-tool aggregate: adoption (A4) plus response quality (AM-2.1 / AM-7.2).

    The quality counters share this row because they share the grouping — same table, same
    window, same tenant filters. `measured_count` is their denominator and is NOT `call_count`:
    a row written before the result extractor existed has no fingerprint, and counting it as a
    healthy answer would turn silence into evidence.
    """

    tool_name: str
    call_count: int
    last_called_at: datetime | None
    measured_count: int = 0
    empty_count: int = 0
    degraded_count: int = 0
    #: Calls that FAILED, either way: a refusal the tool returned as text, or a raise. Until
    #: 2026-10-21 only the first was counted, so the 663 raised calls of that month's window were
    #: on no panel at all.
    error_count: int = 0
    #: The raises among `error_count` (``success = false``) — kept apart because they mean a
    #: different thing to fix: the tool could not even answer.
    raised_count: int = 0
    no_results_count: int = 0
    #: The denominator `no_results_count` must be read against — calls whose answer COULD
    #: say whether it found anything, i.e. whose fingerprint carries `entries`. It is not
    #: `measured_count`: a tool whose extractor reports no count contributes zero to the
    #: numerator by construction, so dividing by every measured call printed a confident
    #: `0/N` for exactly the tools nothing was known about (AF-77).
    results_measurable_count: int = 0
    #: Calls in the window that name no session. Since MCP protocol 2026-07-28
    #: made requests self-contained, the transport carries no session, so this
    #: counts the calls whose spawner did not set the header — the signal that
    #: went unsaid for a week in August 2026 while the page filled with sessions
    #: nobody had.
    unattributed_count: int = 0


#: How a read names a call whose row carries no run kind or no session source: one written
#: before migration 024, or by a client that declared nothing. A filter can ask for exactly those
#: rows, and a count can name them, so "not recorded" is never folded into a kind it is not.
NOT_RECORDED = "not_recorded"


@dataclass(frozen=True)
class CallMarkRow:
    """Calls of one (run kind, session source) pair in a window — both as stored, or
    :data:`NOT_RECORDED` — and how many of them named no session."""

    run_kind: str
    session_source: str
    calls: int
    unattributed: int


@dataclass(frozen=True)
class FunnelData:
    """Aggregate funnel counts for workflow stages."""

    total_sessions: int = 0
    with_search: int = 0
    with_pre_edit_check: int = 0
    with_edit: int = 0
    #: Sessions the Stop hook delivered the end-of-turn checklist to (`completion_checkpoint`,
    #: outcome `delivered`). Says the hook GOT it; whether the agent then used it, nothing here
    #: observes (see the event's definition in `ai_council_shared.hook_events`).
    with_checklist: int = 0
    completed: int = 0


def _session_window_end() -> Any:  # noqa: ANN401 — a SQL expression
    return func.coalesce(AgentSession.ended_at, AgentSession.last_activity_at)


def _sessions_with_tool_call(session_filter: list[Any], tool_names: tuple[str, ...]) -> Any:  # noqa: ANN401
    """Count the sessions in `session_filter` that made an MCP call to one of `tool_names`.

    A session's MCP tool calls live in mcp_tool_call keyed by the MCP-protocol session id, which
    differs from the hook-authored agent_session id (Claude's conversation id). Correlate by an
    exact session_id match (hook-less MCP clients, where the boundary detector authored the row)
    OR by same-user calls inside the session's window (hook-authored sessions). Without the second
    arm the MCP-derived stages counted ~0 for every hook-authored session.
    """
    tool_exists = (
        select(1)
        .where(
            McpToolCall.tool_name.in_(tool_names),
            or_(
                McpToolCall.session_id == AgentSession.session_id,
                and_(
                    AgentSession.user_id.isnot(None),
                    McpToolCall.user_id == AgentSession.user_id,
                    McpToolCall.started_at >= AgentSession.started_at,
                    McpToolCall.started_at <= _session_window_end(),
                ),
            ),
        )
        .exists()
    )
    return select(func.count()).select_from(AgentSession).where(*session_filter, tool_exists)


def _sessions_with_hook_event(session_filter: list[Any], *event_conditions: Any) -> Any:  # noqa: ANN401
    """Count the sessions in `session_filter` with a client hook event matching `event_conditions`.

    The same OR(session_id, user+time) correlation as the MCP stages: session_id matches
    hook-authored sessions directly, while the user+time arm attributes events to MCP-id sessions
    (boundary detector / legacy data) whose id differs from the hook's id.
    """
    hook_exists = (
        select(1)
        .where(
            *event_conditions,
            or_(
                ClientHookEvent.session_id == AgentSession.session_id,
                and_(
                    AgentSession.user_id.isnot(None),
                    ClientHookEvent.user_id == AgentSession.user_id,
                    ClientHookEvent.occurred_at >= AgentSession.started_at,
                    ClientHookEvent.occurred_at <= _session_window_end(),
                ),
            ),
        )
        .exists()
    )
    return select(func.count()).select_from(AgentSession).where(*session_filter, hook_exists)


@dataclass(frozen=True)
class SessionOutcomeRow:
    """A single session's metric value for A/B comparison."""

    session_id: str = ""
    metric_value: float = 0.0
    experiment_id: str = ""


def _tool_call_window(
    *,
    project_id: str | None,
    company_id: str | None,
    window_days: int,
    run_kinds: Collection[str] = (),
) -> list[Any]:
    """The tool calls of a window, a tenant and optionally a project and kinds of run — the
    population every per-tool read of MCP Live counts over, written once so two reads of one page
    cannot count two different windows."""
    window_days = max(1, min(window_days, 365))
    filters: list[Any] = [
        McpToolCall.started_at >= text(f"NOW() - INTERVAL '{window_days} days'"),
    ]
    if project_id:
        filters.append(McpToolCall.project_id == project_id)
    if company_id:
        filters.append(McpToolCall.company_id == company_id)
    if run_kinds:
        filters.append(_run_kind_in(run_kinds))
    return filters


def _unattributed(label: str) -> Label[int]:
    """Calls that name no session, as a labelled count — one rule for every read that counts them."""
    return func.count(McpToolCall.id).filter(McpToolCall.session_id == "").label(label)


def _run_kind_in(run_kinds: Collection[str]) -> ColumnElement[bool]:
    """Rows whose run kind is one of ``run_kinds``; :data:`NOT_RECORDED` selects the NULLs."""
    named = sorted(k for k in run_kinds if k != NOT_RECORDED)
    clauses: list[ColumnElement[bool]] = []
    if named:
        clauses.append(McpToolCall.run_kind.in_(named))
    if NOT_RECORDED in run_kinds:
        clauses.append(McpToolCall.run_kind.is_(None))
    return or_(*clauses)


class AnalyticsStorage:
    """The analytics reads, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def get_workflow_funnel(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        experiment_id: str | None = None,
        cohort: str | None = None,
    ) -> FunnelData:
        """Compute a workflow funnel from session + tool call data.

        Returns aggregate counts for each funnel stage:
        total_sessions -> with_search -> with_pre_edit_check -> with_edit
        -> with_checklist -> completed.

        The two tool stages match tool names against the tuples declared in the
        body below (``search_tools``, ``pre_edit_tools``) — the one place those
        lists live; the edit stage counts ``file_edit`` hook events and the
        checklist stage ``completion_checkpoint`` events whose outcome is
        ``delivered``. This docstring used to restate the lists, and the copy had
        drifted to tools that belonged to no stage and one that no longer exists.
        """
        async with self._session_factory() as session:
            # Base session filter
            session_filter = []
            if project_id:
                session_filter.append(AgentSession.project_id == project_id)
            # ADR-041 phase 7.4: tenant scope (None for admin = all companies).
            if company_id:
                session_filter.append(AgentSession.company_id == company_id)
            if from_ts:
                session_filter.append(AgentSession.started_at >= from_ts)
            if to_ts:
                session_filter.append(AgentSession.started_at <= to_ts)

            # Total sessions matching filters
            total_stmt = select(func.count()).select_from(AgentSession).where(*session_filter)
            total_result = await session.execute(total_stmt)
            total_sessions = int(total_result.scalar_one() or 0)

            if total_sessions == 0:
                return FunnelData()

            # Tool categories — aligned to the ACTUAL dev-assist tools.
            # The previous mapping was wrong: check_conventions_before_editing
            # was filed under "reflection", store_knowledge stood in for the
            # "edit" stage, and the real think_about_* reflection tools were
            # absent entirely.
            search_tools = (
                "search_code", "grep_code", "find_usages", "explore_entity",
                "get_dependency_graph", "get_architecture_overview",
                "brief_me_on", "get_knowledge", "ask_question",
            )
            pre_edit_tools = (
                "check_conventions_before_editing", "find_similar_implementations",
            )

            async def _count(stmt: Any) -> int:  # noqa: ANN401 — internal helper
                return int((await session.execute(stmt)).scalar_one() or 0)

            with_search = await _count(_sessions_with_tool_call(session_filter, search_tools))
            with_pre_edit = await _count(_sessions_with_tool_call(session_filter, pre_edit_tools))
            # Edits are file_edit hook events (the real productive-work signal, not
            # store_knowledge as the old funnel assumed).
            with_edit = await _count(_sessions_with_hook_event(
                session_filter, ClientHookEvent.event_type == HookEvent.FILE_EDIT,
            ))
            # The Stop hook GOT the end-of-turn checklist. `missed` is the same event type
            # with the other outcome, so the outcome is compared, never assumed.
            with_checklist = await _count(_sessions_with_hook_event(
                session_filter,
                ClientHookEvent.event_type == HookEvent.COMPLETION_CHECKPOINT,
                ClientHookEvent.payload["outcome"].astext == "delivered",
            ))

            # Completed = sessions that ended normally
            completed_stmt = (
                select(func.count())
                .select_from(AgentSession)
                .where(
                    *session_filter,
                    AgentSession.ended_at.isnot(None),
                )
            )
            completed_result = await session.execute(completed_stmt)
            completed = int(completed_result.scalar_one() or 0)

        return FunnelData(
            total_sessions=total_sessions,
            with_search=with_search,
            with_pre_edit_check=with_pre_edit,
            with_edit=with_edit,
            with_checklist=with_checklist,
            completed=completed,
        )

    async def get_tool_usage(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        window_days: int = 30,
        run_kinds: Collection[str] = (),
    ) -> Sequence[ToolUsageRow]:
        """Per-tool call counts, last call time, and response quality over the window.

        Returns only tools that WERE called; the gRPC handler merges the
        result with the full roster so never-called tools appear with 0.

        ## The quality counters and their denominator

        `result_fingerprint` (AM-2.1) is JSONB of sanitised, string-valued measurements —
        `"true"`/`"false"`, never booleans, because the PII filter keeps only shapes that cannot
        carry prose. So the filters compare against the STRING.

        `measured_count` counts rows that HAVE a fingerprint, and it is deliberately not
        `call_count`: every row written before the extractor existed carries NULL, and dividing
        by all calls would report those as healthy answers. On this stand that is most of the
        history — two of the three `get_stack_guidance` rows are NULL — so the distinction is
        the difference between a rate and an invention.

        ``run_kinds`` narrows to those kinds of run (:data:`NOT_RECORDED` for rows that carry
        none); empty counts every call.
        """
        async with self._session_factory() as session:
            filters = _tool_call_window(
                project_id=project_id, company_id=company_id, window_days=window_days, run_kinds=run_kinds,
            )
            fingerprint = McpToolCall.result_fingerprint

            def _flag(key: str, name: str) -> Label[int]:
                """Rows whose fingerprint says ``key`` is true, as a labelled filtered count.

                The label is taken here rather than by the caller so the expression is complete
                at one place — a `.label()` bolted on outside is where a copy-paste drops the
                name and two columns quietly become one.
                """
                return func.count(McpToolCall.id).filter(
                    fingerprint[key].astext == "true",
                ).label(name)

            stmt = (
                select(
                    McpToolCall.tool_name,
                    func.count(McpToolCall.id).label("call_count"),
                    func.max(McpToolCall.started_at).label("last_called_at"),
                    func.count(McpToolCall.id)
                    .filter(fingerprint.isnot(None))
                    .label("measured_count"),
                    _flag("empty", "empty_count"),
                    _flag("degraded", "degraded_count"),
                    # A failed call, whichever way it failed. A raise is recorded with
                    # ``success = false`` and an empty fingerprint (`mcp_server.telemetry.wrap`),
                    # so the fingerprint alone never sees it.
                    func.count(McpToolCall.id).filter(
                        or_(fingerprint["error"].astext == "true", McpToolCall.success.is_(False)),
                    ).label("error_count"),
                    func.count(McpToolCall.id).filter(
                        McpToolCall.success.is_(False),
                    ).label("raised_count"),
                    # "found nothing", which `empty` cannot see: a tool that finds nothing
                    # still returns a well-formed envelope, so its answer has characters.
                    func.count(McpToolCall.id).filter(
                        fingerprint["entries"].astext == "0",
                    ).label("no_results_count"),
                    # …and how many calls could have answered that question at all. A
                    # tool whose extractor reports no `entries` is UNMEASURABLE on this
                    # axis, which is a third state next to "found something" and "found
                    # nothing" — the same tri-state `followup.py` already applies to
                    # search emptiness, and for the same reason: guessing zero makes the
                    # metric read healthiest exactly where it knows least.
                    func.count(McpToolCall.id).filter(
                        fingerprint["entries"].isnot(None),
                    ).label("results_measurable_count"),
                    # Same grouping, so no second query: a call with no session
                    # is one nobody named (see ToolUsageRow.unattributed_count).
                    _unattributed("unattributed_count"),
                )
                .where(*filters)
                .group_by(McpToolCall.tool_name)
            )
            rows = (await session.execute(stmt)).all()
            return [
                ToolUsageRow(
                    tool_name=r.tool_name,
                    call_count=int(r.call_count),
                    last_called_at=r.last_called_at,
                    measured_count=int(r.measured_count or 0),
                    empty_count=int(r.empty_count or 0),
                    degraded_count=int(r.degraded_count or 0),
                    error_count=int(r.error_count or 0),
                    raised_count=int(r.raised_count or 0),
                    no_results_count=int(r.no_results_count or 0),
                    results_measurable_count=int(r.results_measurable_count or 0),
                    unattributed_count=int(r.unattributed_count or 0),
                )
                for r in rows
            ]

    async def get_call_marks(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        window_days: int = 30,
    ) -> Sequence[CallMarkRow]:
        """Calls in the window by (run kind, session source), each with its unattributed count.

        Deliberately NOT narrowed by kind of run: the reader takes from it both the counts a
        kind filter shows beside each kind — which must not move when another kind is selected —
        and, narrowing in memory, the causes of the unattributed calls inside the selection. One
        grouping answers both, so the two cannot disagree about a row.
        """
        kind = func.coalesce(McpToolCall.run_kind, NOT_RECORDED).label("run_kind")
        source = func.coalesce(McpToolCall.session_source, NOT_RECORDED).label("session_source")
        window = _tool_call_window(project_id=project_id, company_id=company_id, window_days=window_days)
        stmt = (
            select(kind, source, func.count(McpToolCall.id).label("calls"), _unattributed("unattributed"))
            .where(*window)
            .group_by(kind, source)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [
            CallMarkRow(
                run_kind=r.run_kind, session_source=r.session_source,
                calls=int(r.calls), unattributed=int(r.unattributed or 0),
            )
            for r in rows
        ]

    async def get_slowest_tools(
        self,
        *,
        project_id: str | None = None,
        company_id: str | None = None,
        limit: int = 5,
    ) -> Sequence[SlowToolRow]:
        """Top-N slowest MCP tools by p95 latency over the last 24h.

        Tools with fewer than 5 calls in the window are excluded as noise.
        Window is fixed (24h) — see ADR for rationale: a single window keeps
        the SQL trivial and the partition pruner can use the started_at
        constraint directly. The 5-call floor stops one-off slow calls
        (e.g. cold-start of `list_projects`) from dominating the panel.
        """
        async with self._session_factory() as session:
            filters: list[Any] = [
                McpToolCall.started_at >= text("NOW() - INTERVAL '24 hours'"),
            ]
            if project_id:
                filters.append(McpToolCall.project_id == project_id)
            # ADR-041 phase 7.4: tenant scope (None for admin = all companies).
            if company_id:
                filters.append(McpToolCall.company_id == company_id)
            stmt = (
                select(
                    McpToolCall.tool_name,
                    func.percentile_cont(0.95)
                    .within_group(McpToolCall.duration_ms.asc())
                    .label("p95"),
                    func.count(McpToolCall.id).label("call_count"),
                )
                .where(*filters)
                .group_by(McpToolCall.tool_name)
                .having(func.count(McpToolCall.id) >= 5)
                .order_by(text("p95 DESC"))
                .limit(limit)
            )
            result = await session.execute(stmt)
            return [
                SlowToolRow(
                    tool_name=row.tool_name,
                    latency_p95_ms=int(row.p95 or 0),
                    call_count=int(row.call_count or 0),
                )
                for row in result.all()
            ]

    async def get_ab_comparison_data(
        self,
        *,
        experiment_id: str,
        metric_name: str,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        company_id: str | None = None,
    ) -> list[SessionOutcomeRow]:
        """Fetch session outcome metric values for A/B comparison.

        Returns one row per session that has an outcome and belongs to a
        session whose ``feature_flags_snapshot`` contains the experiment.
        The metric_name maps to a column on ``session_outcome``.
        """
        # Map metric names to SessionOutcome columns
        metric_column_map: dict[str, Any] = {
            "smells_introduced": SessionOutcome.smells_introduced,
            "smells_before": SessionOutcome.smells_before,
            "smells_after": SessionOutcome.smells_after,
            "conventions_violated_must": SessionOutcome.conventions_violated_must,
            "conventions_violated_should": SessionOutcome.conventions_violated_should,
            "rework_rate": SessionOutcome.rework_rate,
            "total_mcp_calls": SessionOutcome.total_mcp_calls,
            "unique_tools_used": SessionOutcome.unique_tools_used,
            "reanalysis_duration_ms": SessionOutcome.reanalysis_duration_ms,
            "knowledge_entries_created": SessionOutcome.knowledge_entries_created,
        }

        column = metric_column_map.get(metric_name)
        if column is None:
            return []

        async with self._session_factory() as session:
            filters = [
                SessionOutcome.session_id == AgentSession.session_id,
                column.isnot(None),
            ]
            # ADR-041 phase 7.4: tenant scope (None for admin = all companies).
            if company_id:
                filters.append(AgentSession.company_id == company_id)
            if from_ts:
                filters.append(AgentSession.started_at >= from_ts)
            if to_ts:
                filters.append(AgentSession.started_at <= to_ts)

            stmt = (
                select(
                    AgentSession.session_id,
                    column.label("metric_value"),
                )
                .select_from(AgentSession)
                .join(SessionOutcome, SessionOutcome.session_id == AgentSession.session_id)
                .where(*filters)
            )
            result = await session.execute(stmt)
            rows = result.all()

        return [
            SessionOutcomeRow(
                session_id=r.session_id,
                metric_value=float(r.metric_value),
                experiment_id=experiment_id,
            )
            for r in rows
        ]

    @circuit_breaker("telemetry_db")
    @retry_with_backoff(max_attempts=3)
    async def count_checkpoint_outcomes(
        self,
        *,
        company_id: str | None = None,
        window_days: int = 30,
    ) -> dict[str, int]:
        """How many completion checkpoints were delivered and how many were missed.

        Keyed by the `outcome` the hook printed — `delivered` or `missed` — so the caller gets
        BOTH sides and can divide. Counting only the misses would hand a reader a numerator with
        no population: 9 misses is a broken checkpoint when there were 3 deliveries and a quiet
        week when there were 9 000.

        An outcome this code does not know is returned under its own key rather than dropped or
        folded into one of the two: a name that arrives here and is not counted anywhere is how a
        new value looks exactly like none at all.
        """
        window_days = max(1, min(window_days, 365))
        async with self._session_factory() as session:
            filters: list[Any] = [
                ClientHookEvent.event_type == HookEvent.COMPLETION_CHECKPOINT,
                ClientHookEvent.occurred_at
                >= text(f"NOW() - INTERVAL '{window_days} days'"),
            ]
            if company_id:
                filters.append(ClientHookEvent.company_id == company_id)
            outcome = ClientHookEvent.payload["outcome"].astext
            rows = (
                await session.execute(
                    select(outcome.label("outcome"), func.count().label("rows"))
                    .where(*filters)
                    .group_by(outcome),
                )
            ).all()
        return {str(row.outcome or "unknown"): int(row.rows) for row in rows}
