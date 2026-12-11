"""gRPC servicer for task-workspace-service (ADR-034).

T-WD-005 lands ``GetTaskDiff`` (cache-pull from agent via agent-gateway)
and ``InvalidateTaskDiff`` (force-evict).  ``EnrichTaskDiff`` (T-WD-006)
and ``WatchTaskDiff`` (T-WD-010) remain ``NotImplementedError`` stubs.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any, Protocol, cast

import grpclib
from ai_council_proto.ai_council.common.v1 import DegradedSource
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    DomainJsonResponse,
    GraphServiceStub,
    MapPathsToFqnRequest,
    MapPathsToFqnResponse,
    ProjectEntityRequest,
    ProjectRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetTaskRequest,
    GetTaskResponse,
    StateServiceStub,
    Task,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    ApplicableConvention,
    DiffFile,
    EnrichTaskDiffRequest,
    EnrichTaskDiffResponse,
    FileFqnBinding,
    GetTaskAnalysisReportRequest,
    GetTaskAnalysisReportResponse,
    GetTaskDiffRequest,
    GetTaskDiffResponse,
    ImpactSummary,
    InvalidateTaskDiffRequest,
    InvalidateTaskDiffResponse,
    SmellDelta,
    StoreTaskAnalysisReportRequest,
    StoreTaskAnalysisReportResponse,
    TaskAnalysisDelta,
    TaskAnalysisReport,
    TaskCommit,
    TaskDiffEvent,
    TaskSmell,
    TaskWorkspaceServiceBase,
    WatchTaskDiffRequest,
)
from ai_council_shared.degradation import Fetched, degraded_marker, gather_sections
from ai_council_shared.grpc_client import (
    DEFAULT_GRPC_TIMEOUT_S,
    one_shot_call,
)
from grpclib import GRPCError

from task_workspace_service.analysis_delta import compute_smell_delta
from task_workspace_service.cache import (
    DiffCache,
    analysis_cache_key,
    analysis_latest_cache_key,
    diff_cache_key,
    enrichment_cache_key,
)
from task_workspace_service.config import settings
from task_workspace_service.dispatch import (
    AgentStubFactory,
    GetDiffDispatchError,
    dispatch_get_diff_for_task,
)
from task_workspace_service.enrichment import (
    anticipated_node_types,
    convention_matches_synthesised,
    file_basename,
    synthesize_fqn_candidates,
)
from task_workspace_service.event_bus import TaskDiffEventBus
from task_workspace_service.repository import TaskWorkspaceRepository

logger = logging.getLogger(__name__)


def _degraded_sources(markers: list[dict[str, str]]) -> list[DegradedSource]:
    """Carry declared degradation onto the wire (AM-1.6.b-1, AF-75).

    Dropping it here would be the same defect the field exists to fix, one hop later:
    the enrichment would reach the panel and `check_diff_conventions` looking complete.
    """
    return [
        DegradedSource(
            kind=m.get("kind", ""),
            target=m.get("target", ""),
            detail=m.get("detail", ""),
        )
        for m in markers
    ]


def _parse_domain_json(resp: object) -> list[dict[str, Any]]:
    """Decode a ``DomainJsonResponse.json_payload`` into a Python list.

    graph-service wraps every domain RPC's payload in a JSON envelope;
    this helper hides that detail from the servicer call sites.  Empty
    payload (or scalar) collapses to an empty list so downstream
    iteration is unconditional.
    """
    payload = getattr(resp, "json_payload", "") or ""
    if not payload:
        return []
    try:
        decoded = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(decoded, list):
        return decoded
    if isinstance(decoded, dict):
        # Some domain RPCs wrap the list under a key (e.g. "conventions");
        # accept either shape so we don't have to special-case per RPC.
        for value in decoded.values():
            if isinstance(value, list):
                return value
        return [decoded]
    return []


def _to_task_smell(smell: dict[str, str]) -> TaskSmell:
    """Map a normalised smell dict (from ``compute_smell_delta``) to proto."""
    return TaskSmell(
        smell_type=smell.get("smell_type", ""),
        severity=smell.get("severity", ""),
        category=smell.get("category", ""),
        description=smell.get("description", ""),
        entity_fqn=smell.get("entity_fqn", ""),
        file_path=smell.get("file_path", ""),
    )


def _extract_repo_anchors(repo_state_json: str) -> str:
    """``{repo_name: base_commit}`` JSON from a task's repo_state (M5.5).

    Defensive: malformed state degrades to the legacy single-anchor
    behaviour (empty string) rather than failing the diff.
    """
    if not repo_state_json:
        return ""
    try:
        state = json.loads(repo_state_json)
    except ValueError:
        return ""
    if not isinstance(state, dict):
        return ""
    anchors = {
        name: str(entry.get("base_commit") or "")
        for name, entry in state.items()
        if isinstance(entry, dict) and entry.get("base_commit")
    }
    return json.dumps(anchors, sort_keys=True) if anchors else ""


class _SupportsGetTask(Protocol):
    """Subset of ``StateServiceStub`` we depend on (test-injection seam).

    ``timeout`` defaults to the generic deadline rather than to ``None``. The
    difference matters: these are plain unary reads with no application budget
    anywhere in the path (case 1), so "the caller said nothing" has exactly one
    right answer and the default gives it. Where "no deadline" IS a legitimate
    answer — a dispatch whose request carries its own budget, and whose armed
    form must wait indefinitely — the parameter carries no default at all, so
    the caller is forced to decide (see ``dispatch.py``). What must never come
    back is ``= None``: that spelling meant "wait forever" for anyone who
    forgot to pass a value.
    """

    async def get_task(
        self,
        get_task_request: GetTaskRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> GetTaskResponse: ...


class _SupportsGraphRpcs(Protocol):
    """Subset of ``GraphServiceStub`` we depend on (test-injection seam)."""

    async def map_paths_to_fqn(
        self,
        map_paths_to_fqn_request: MapPathsToFqnRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> MapPathsToFqnResponse: ...

    async def get_conventions_for_path(
        self,
        conventions_for_path_request: ConventionsForPathRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse: ...

    async def get_conventions(
        self,
        project_request: ProjectRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse: ...

    # T-WD-011 v2 surface — graph composition for smells + impact.
    async def get_smells(
        self,
        project_request: ProjectRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse: ...

    async def get_impact(
        self,
        project_entity_request: ProjectEntityRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse: ...


StateStubFactory = Callable[[], _SupportsGetTask]
GraphStubFactory = Callable[[], _SupportsGraphRpcs]


def _default_state_stub_factory() -> _SupportsGetTask:
    """Production stub source — short-lived channel per single RPC.

    Same one-shot pattern rag-service uses for state-service calls;
    a future ADR-032 channel-pool retrofit would land behind this
    Protocol without changing call sites.
    """
    return _OneShotStateStub()


def _default_graph_stub_factory() -> _SupportsGraphRpcs:
    return _OneShotGraphStub()


class _OneShotStateStub:
    """Open channel on demand; close after each RPC.  Locals-only pattern
    for channel + stub — see the sibling ``_OneShotGraphStub`` docstring
    for the concurrency rationale.  No production caller fans out
    parallel ``get_task`` RPCs today, but applying the pattern
    pre-emptively keeps the contract symmetric and future-proofs
    against the same race surfacing here.
    """

    async def get_task(
        self,
        get_task_request: GetTaskRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> GetTaskResponse:
        # On the STUB, not the call: betterproto reads a per-call `timeout=None`
        # as "inherit the stub's default", so that spelling cannot express "no
        # deadline" (post-mortem 836b87d2 / b3e3e78c). Here it can.
        return await one_shot_call(
            StateServiceStub,
            settings.state_service_address,
            lambda stub: stub.get_task(get_task_request),
            timeout=timeout,
        )


class _OneShotGraphStub:
    """Open channel on demand; close after each RPC.  Same pattern as
    ``_OneShotStateStub`` / ``_OneShotAgentStub``.

    ``_call`` uses LOCAL variables for channel + stub, not instance
    attributes.  EnrichTaskDiff v2 fans out via
    ``asyncio.gather(*get_impact(fqn))`` over many entities (Finding
    in 2026-05-27 E2E run); previously each concurrent ``_call``
    overwrote ``self._channel``, so the first task's ``finally`` would
    close the second task's channel mid-flight and surface as
    "Connection lost" warnings in EnrichTaskDiff logs while silently
    dropping that entity's impact contribution.  Locals isolate the
    channel lifecycle to the coroutine that opened it.
    """

    async def _call(
        self, rpc_name: str, request: object, *, timeout: float | None,
    ) -> object:
        # See `_OneShotStateStub.get_task` — the deadline belongs on the stub. This class
        # arrived at `one_shot_call`'s shape first, privately, for one file; the helper is
        # that shape one level up, so the locals-only invariant this docstring records is
        # now held in one place for all fifteen one-shot stubs rather than fifteen.
        return await one_shot_call(
            GraphServiceStub,
            settings.graph_service_address,
            lambda stub: getattr(stub, rpc_name)(request),
            timeout=timeout,
        )

    async def map_paths_to_fqn(
        self,
        map_paths_to_fqn_request: MapPathsToFqnRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> MapPathsToFqnResponse:
        return await self._call(  # type: ignore[return-value]
            "map_paths_to_fqn", map_paths_to_fqn_request, timeout=timeout,
        )

    async def get_conventions_for_path(
        self,
        conventions_for_path_request: ConventionsForPathRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse:
        return await self._call(  # type: ignore[return-value]
            "get_conventions_for_path",
            conventions_for_path_request,
            timeout=timeout,
        )

    async def get_conventions(
        self,
        project_request: ProjectRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse:
        return await self._call(  # type: ignore[return-value]
            "get_conventions", project_request, timeout=timeout,
        )

    # T-WD-011 — graph composition surface for EnrichTaskDiff v2.
    async def get_smells(
        self,
        project_request: ProjectRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse:
        return await self._call(  # type: ignore[return-value]
            "get_smells", project_request, timeout=timeout,
        )

    async def get_impact(
        self,
        project_entity_request: ProjectEntityRequest,
        *,
        timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    ) -> DomainJsonResponse:
        return await self._call(  # type: ignore[return-value]
            "get_impact", project_entity_request, timeout=timeout,
        )


class TaskWorkspaceServiceImpl(TaskWorkspaceServiceBase):
    def __init__(
        self,
        repository: TaskWorkspaceRepository,
        cache: DiffCache,
        *,
        state_stub_factory: StateStubFactory | None = None,
        agent_stub_factory: AgentStubFactory | None = None,
        graph_stub_factory: GraphStubFactory | None = None,
        event_bus: TaskDiffEventBus | None = None,
    ) -> None:
        self._repo = repository
        self._cache = cache
        self._state_stub_factory = state_stub_factory or _default_state_stub_factory
        self._agent_stub_factory = agent_stub_factory
        self._graph_stub_factory = graph_stub_factory or _default_graph_stub_factory
        # T-WD-010 — in-process pub/sub fed by the NATS subscriber.
        # Default standalone bus lets tests construct the servicer
        # without standing up the bus separately; production wiring
        # in main.py shares the same bus instance with the subscriber.
        self._event_bus = event_bus or TaskDiffEventBus()

    # ------------------------------------------------------------------
    # GetTaskDiff
    # ------------------------------------------------------------------

    async def get_task_diff(
        self, get_task_diff_request: GetTaskDiffRequest,
    ) -> GetTaskDiffResponse:
        req = get_task_diff_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_id is required",
            )

        # 1) If-None-Match short-circuit — try Redis directly on the
        #    supplied etag.  A hit means we already have the bytes for
        #    the diff identity the client says it has; reply
        #    not_modified so the client skips downloading the body.
        if req.if_none_match:
            cached = await self._cache.get_diff(req.if_none_match)
            if cached is not None:
                return GetTaskDiffResponse(
                    raw_diff="",
                    files=[],
                    files_changed=cached.files_changed,
                    lines_added=cached.lines_added,
                    lines_removed=cached.lines_removed,
                    head_sha=cached.head_sha,
                    working_tree_hash=cached.working_tree_hash,
                    base_commit=cached.base_commit,
                    etag=cached.etag,
                    not_modified=True,
                    commits_ahead=cached.commits_ahead,
                    untracked_omitted=cached.untracked_omitted,
                    commits_ahead_basis=cached.commits_ahead_basis,
                    commits=cached.commits,
                    commits_omitted=cached.commits_omitted,
                )

        # 2) Look up the task in state-service for vm_id + base_commit.
        task = await self._fetch_task(req.task_id)
        if not task.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"task {req.task_id} has no vm_id (not attached to a developer VM)",
            )

        base_commit = req.base_commit or (task.base_commit or "")
        # ADR-046 (M5.5): per-repo diff anchors for multi-repo stands —
        # {repo_name: base_commit} extracted from the task's repo_state.
        # Empty for legacy single-repo tasks (the scalar anchor applies).
        repo_anchors_json = _extract_repo_anchors(task.repo_state_json)

        # 3) Dispatch to the agent via agent-gateway.  Translate the
        #    single dispatcher exception into the matching gRPC status.
        paths_tuple: tuple[str, ...] = tuple(req.paths or ())
        try:
            agent_resp = await dispatch_get_diff_for_task(
                vm_id=task.vm_id,
                task_id=task.id,
                base_commit=base_commit,
                include_untracked=req.include_untracked,
                staged_only=req.staged_only,
                paths=paths_tuple,
                repo_anchors_json=repo_anchors_json,
                commit_sha=req.commit_sha,
                working_tree_only=req.working_tree_only,
                agent_stub_factory=self._agent_stub_factory,
            )
        except GetDiffDispatchError as exc:
            # Agent-side / transport failures collapse to UNAVAILABLE so
            # callers can decide whether to retry.
            #
            # KNOWN DEFECT, do not read the old comment here as reassurance.
            # It used to say every caller fault was "already filtered above
            # (empty vm_id / task_id)".  That is FALSE for `commit_sha`,
            # which is caller-supplied and validated by the AGENT: a sha that
            # is malformed, or real but owned by no repository of the stand,
            # arrives here as a caller fault wearing UNAVAILABLE.
            #
            # The gateway classifies correctly on what it is given
            # (`is_upstream_fault` counts UNAVAILABLE), so such a request
            # feeds the `task_workspace` circuit breaker and one operator
            # clicking a bad commit can open it for EVERY reader.  Measured
            # live 2026-08-26 while the multi-repo commit defect was live:
            # healthy diff reads 500'd for the reset window.
            #
            # Fixing it properly needs the agent to say WHICH kind of failure
            # it had — the error is a bare string today, and classifying by
            # its text is the exact anti-pattern this repo already records.
            # Until then the trigger is gone (get_diff no longer fails on a
            # repo that simply does not own the sha) but the amplifier stays.
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, str(exc),
            ) from exc

        # 4) Build the response.  ETag = the cache key derived from
        #    the agent-reported identity; the same value the file
        #    watcher in T-WD-010 will report for invalidation.
        etag = diff_cache_key(
            task.id,
            agent_resp.head_sha,
            agent_resp.working_tree_hash,
            staged_only=req.staged_only,
            paths=paths_tuple,
            commit_sha=req.commit_sha,
            working_tree_only=req.working_tree_only,
        )
        files = [
            DiffFile(
                path=entry.path,
                old_path=entry.old_path,
                # New agents derive change_type from `git diff
                # --name-status` and pass it through; older agents leave
                # it empty, in which case we fall back to the previous
                # untracked-only heuristic so a rolling deploy stays
                # behaviour-compatible.  Without the passthrough every
                # new file committed on a task branch was reported as
                # MODIFIED, opening the workspace UI in split mode for
                # diffs that had no before-side to compare against.
                change_type=(
                    entry.change_type
                    or ("ADDED" if entry.is_untracked else "MODIFIED")
                ),
                lines_added=entry.lines_added,
                lines_removed=entry.lines_removed,
                is_untracked=entry.is_untracked,
                collapsed_file_count=entry.collapsed_file_count,
                in_working_tree=entry.in_working_tree,
            )
            for entry in agent_resp.files
        ]
        task_commits = [
            TaskCommit(
                sha=c.sha,
                subject=c.subject,
                author_name=c.author_name,
                committed_at_unix=c.committed_at_unix,
                lines_added=c.lines_added,
                lines_removed=c.lines_removed,
                pushed=c.pushed,
                repo=c.repo,
                files=[
                    DiffFile(
                        path=f.path,
                        old_path=f.old_path,
                        change_type=f.change_type or "MODIFIED",
                        lines_added=f.lines_added,
                        lines_removed=f.lines_removed,
                        is_untracked=f.is_untracked,
                        collapsed_file_count=f.collapsed_file_count,
                        # A file inside a past commit is not working-tree
                        # state; the flag is about staging, which does not
                        # apply to history.
                        in_working_tree=False,
                    )
                    for f in c.files
                ],
                files_omitted=c.files_omitted,
            )
            for c in agent_resp.commits
        ]

        # ``not_modified`` semantics on the post-fetch path: if the
        # caller's etag matches the freshly-computed identity, the
        # body is unchanged from what they have — reply without it.
        not_modified = bool(req.if_none_match) and req.if_none_match == etag

        response = GetTaskDiffResponse(
            raw_diff="" if not_modified else agent_resp.diff,
            files=[] if not_modified else files,
            files_changed=agent_resp.files_changed,
            lines_added=agent_resp.lines_added,
            lines_removed=agent_resp.lines_removed,
            head_sha=agent_resp.head_sha,
            working_tree_hash=agent_resp.working_tree_hash,
            base_commit=base_commit,
            etag=etag,
            not_modified=not_modified,
            commits_ahead=agent_resp.commits_ahead,
            untracked_omitted=agent_resp.untracked_omitted,
            commits_ahead_basis=agent_resp.commits_ahead_basis,
            commits=task_commits,
            commits_omitted=agent_resp.commits_omitted,
        )

        # 5) Cache the FULL response (with body) so subsequent readers
        #    get the bytes; cache the body even if THIS caller asked
        #    for not_modified — they're saving bandwidth, not
        #    populating the cache for others.
        body_response = GetTaskDiffResponse(
            raw_diff=agent_resp.diff,
            files=files,
            files_changed=agent_resp.files_changed,
            lines_added=agent_resp.lines_added,
            lines_removed=agent_resp.lines_removed,
            head_sha=agent_resp.head_sha,
            working_tree_hash=agent_resp.working_tree_hash,
            base_commit=base_commit,
            etag=etag,
            not_modified=False,
            commits_ahead=agent_resp.commits_ahead,
            untracked_omitted=agent_resp.untracked_omitted,
            commits_ahead_basis=agent_resp.commits_ahead_basis,
            commits=task_commits,
            commits_omitted=agent_resp.commits_omitted,
        )
        await self._cache.set_diff(etag, body_response)

        # 6) Persist the snapshot row.  Idempotent — repeat
        #    observations of the same identity collapse via
        #    ON CONFLICT DO NOTHING.
        await self._repo.record_snapshot(
            task_id=task.id,
            head_sha=agent_resp.head_sha,
            working_tree_hash=agent_resp.working_tree_hash,
        )

        logger.info(
            "GetTaskDiff: served from agent task=%s etag=%s not_modified=%s bytes=%d",
            task.id, etag, not_modified, len(agent_resp.diff),
        )
        return response

    # ------------------------------------------------------------------
    # InvalidateTaskDiff — drops every cached key for the task
    # ------------------------------------------------------------------

    async def invalidate_task_diff(
        self, invalidate_task_diff_request: InvalidateTaskDiffRequest,
    ) -> InvalidateTaskDiffResponse:
        if not invalidate_task_diff_request.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_id is required",
            )
        deleted = await self._cache.evict_for_task(
            invalidate_task_diff_request.task_id,
        )
        return InvalidateTaskDiffResponse(evicted=deleted > 0)

    async def store_task_analysis_report(
        self, store_task_analysis_report_request: StoreTaskAnalysisReportRequest,
    ) -> StoreTaskAnalysisReportResponse:
        """Compute the real before/after smell delta + cache report+delta.

        The orchestrator's ``TaskAnalysisWorkflow`` ran the L1-L10 pipeline on the
        task work-tree snapshot and hands the JSON report here. We diff its smells
        against main's smells in the graph (``graph.GetSmells``) and cache the
        report+delta under ``task_workspace:{task_id}:{head_sha}:analysis``.
        """
        req = store_task_analysis_report_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        try:
            report = json.loads(req.report_json) if req.report_json else {}
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"report_json is not valid JSON: {exc}",
            ) from exc

        task_smells = report.get("smells") or []
        main_smells = await self._fetch_main_smells(req.project_id)
        delta_available = main_smells is not None

        if delta_available:
            result = compute_smell_delta(task_smells, main_smells or [])
            delta = TaskAnalysisDelta(
                added=[_to_task_smell(s) for s in result.added],
                resolved=[_to_task_smell(s) for s in result.resolved],
                unchanged_count=result.unchanged_count,
                main_smell_count=result.main_count,
                task_smell_count=result.task_count,
                delta_available=True,
            )
        else:
            # Main baseline unreadable — don't fabricate an "all added" delta.
            # Empty lists + the false flag tell consumers to show "unavailable".
            result = compute_smell_delta(task_smells, [])
            delta = TaskAnalysisDelta(
                task_smell_count=result.task_count,
                delta_available=False,
            )
        report_msg = TaskAnalysisReport(
            task_id=req.task_id,
            project_id=req.project_id,
            head_sha=req.head_sha,
            base_commit=req.base_commit,
            generated_at=req.generated_at,
            computed_at=datetime.now(UTC).isoformat(),
            report_json=req.report_json,
            delta=delta,
        )
        # Write under the head_sha-keyed entry (provenance / same-HEAD
        # overwrite) AND the stable per-task "latest" pointer so the read RPC
        # (GetTaskAnalysisReport) can serve the most recent result without
        # knowing which HEAD it ran against (T11.5.c.2.c).
        await self._cache.set_analysis(
            analysis_cache_key(req.task_id, req.head_sha), report_msg,
        )
        await self._cache.set_analysis(
            analysis_latest_cache_key(req.task_id), report_msg,
        )
        logger.info(
            "StoreTaskAnalysisReport: task=%s added=%d resolved=%d unchanged=%d "
            "(main=%d task=%d)",
            req.task_id, len(delta.added), len(delta.resolved),
            delta.unchanged_count, delta.main_smell_count, delta.task_smell_count,
        )
        return StoreTaskAnalysisReportResponse(report=report_msg)

    async def get_task_analysis_report(
        self, get_task_analysis_report_request: GetTaskAnalysisReportRequest,
    ) -> GetTaskAnalysisReportResponse:
        """Return the latest cached task-local analysis report (T11.5.c.2.c).

        Reads the per-task "latest" pointer written by
        ``store_task_analysis_report``. ``NOT_FOUND`` when no analysis has run
        for the task (or the cached entry expired) — the api-gateway maps that
        to HTTP 404 so the UI shows "no analysis yet, click Run".
        """
        req = get_task_analysis_report_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        report = await self._cache.get_analysis(
            analysis_latest_cache_key(req.task_id),
        )
        if report is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"no task-local analysis report for task {req.task_id}",
            )
        return GetTaskAnalysisReportResponse(report=report)

    async def _fetch_main_smells(
        self, project_id: str,
    ) -> list[dict[str, Any]] | None:
        """Read main-branch smells from the graph.

        Returns the smell rows on success (possibly ``[]`` for a clean project),
        or ``None`` when the graph call FAILED. The caller must distinguish these:
        a failure must not masquerade as "no smells on main" (which would render
        every task smell as newly introduced). A graph hiccup must not fail the
        whole store — the report still has value — so we degrade to a delta marked
        unavailable rather than erroring the workflow.
        """
        graph = self._graph_stub_factory()
        try:
            resp = await graph.get_smells(ProjectRequest(project_id=project_id))
        except GRPCError as exc:
            logger.warning(
                "StoreTaskAnalysisReport: graph.get_smells failed "
                "(delta vs main marked unavailable): %s",
                exc.message or exc,
            )
            return None
        return _parse_domain_json(resp)

    # ------------------------------------------------------------------
    # Forward-looking stubs
    # ------------------------------------------------------------------

    async def enrich_task_diff(
        self, enrich_task_diff_request: EnrichTaskDiffRequest,
    ) -> EnrichTaskDiffResponse:
        req = enrich_task_diff_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_id is required",
            )

        # 1) If-None-Match short-circuit on the enrichment cache.
        if req.if_none_match:
            cached = await self._cache.get_enrichment(req.if_none_match)
            if cached is not None:
                return EnrichTaskDiffResponse(
                    file_to_fqn=[],
                    applicable_conventions=[],
                    head_sha=cached.head_sha,
                    working_tree_hash=cached.working_tree_hash,
                    etag=cached.etag,
                    not_modified=True,
                )

        # 2) Resolve the diff.  Going through the public RPC means we
        #    benefit from the same cache + state lookups + error
        #    mapping the diff path already documents.  Cost: one extra
        #    state.GetTask round-trip per enrichment when the diff
        #    isn't already cached.  Acceptable for v1.
        diff_resp = await self.get_task_diff(
            GetTaskDiffRequest(
                task_id=req.task_id,
                include_untracked=True,
            ),
        )

        # 3) Look up project_id (needed for graph RPCs).
        task = await self._fetch_task(req.task_id)

        enrichment_etag = enrichment_cache_key(
            task.id, diff_resp.head_sha, diff_resp.working_tree_hash,
        )

        # Cache cold but identity matches the supplied etag — re-warm
        # path mirrors GetTaskDiff's late-short-circuit.  Counts as a
        # cache miss for the matcher; we still walk the conventions
        # below so a re-warmed entry has the full payload.
        late_not_modified = bool(req.if_none_match) and req.if_none_match == enrichment_etag

        # 4) Phase 1 — known paths via graph.MapPathsToFqn.
        paths = [f.path for f in diff_resp.files if f.path]
        known_map: dict[str, list[str]] = {}
        #: The spelling the PROJECT stores each found file under. The machine sends a path from
        #: the repository root and the graph may hold it with the repository segment in front, so
        #: this is what the path-keyed reads below (problems, findings) have to compare — the
        #: caller's own spelling matches nothing on such a project (ADR-186, amended 2026-10-16).
        #:
        #: Both of these stop HERE by decision, not by oversight: `FileFqnBinding` keeps naming the
        #: file by the path its reader asked about (the diff's own), and what the graph calls it is
        #: of no use to a panel or a tool that never asks the graph by path. The ambiguity DOES
        #: cross, as a `degraded` marker below — because that one changes what the answer means.
        stored_paths: dict[str, str] = {}
        #: A path that names TWO files, with the ones it could mean. Not the same fact as "not in
        #: the graph", and the reader is owed the difference.
        ambiguous_paths: dict[str, list[str]] = {}
        if paths:
            graph = self._graph_stub_factory()
            try:
                map_resp = await graph.map_paths_to_fqn(
                    MapPathsToFqnRequest(project_id=task.project_id, paths=paths),
                )
            except GRPCError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.UNAVAILABLE,
                    f"graph.map_paths_to_fqn failed: {exc.message or exc}",
                ) from exc
            for entry in map_resp.entries:
                known_map[entry.path] = list(entry.fqns)
                if entry.stored_path:
                    stored_paths[entry.path] = entry.stored_path
                if entry.ambiguous:
                    ambiguous_paths[entry.path] = list(entry.ambiguous)

        file_bindings: list[FileFqnBinding] = []
        # Convention key → (entry, set-of-paths) accumulator so the
        # output stays deduped + carries the per-convention file list.
        applicable_acc: dict[str, dict[str, Any]] = {}

        # 5) Phase 1 cont. — for each KNOWN path, ask graph for the
        #    bound conventions (parent-chain aware).
        for path in paths:
            fqns = known_map.get(path, [])
            provisional = not fqns
            # A tie gets NO anticipated FQN. Synthesising one is a guess about a file the graph
            # does have — twice — and whatever it then matched would be reported as a rule for a
            # file nobody identified. The marker below says what happened instead.
            file_bindings.append(FileFqnBinding(
                path=path,
                fqns=(
                    fqns
                    or ([] if path in ambiguous_paths
                        else self._synth_fqns_fallback(task.project_id, path))
                ),
                provisional=provisional,
            ))
            if provisional:
                # Phase 2 handles unknowns below.
                continue
            try:
                conv_payload = await self._fetch_conventions_for_path(
                    task.project_id, path, task.branch,
                )
            except GRPCError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.UNAVAILABLE,
                    f"graph.get_conventions_for_path failed: {exc.message or exc}",
                ) from exc
            for conv in conv_payload:
                self._accumulate_convention(
                    applicable_acc, conv, path, provisional=False,
                )

        # 6) Phase 2 — unknown paths.  Load all enabled conventions
        #    once; evaluate ``binding_conditions`` in-process against
        #    synthesised FQNs.  Skipped when there are no unknowns.
        # An ambiguous path is not an unknown one: the in-process matcher works on a synthesised
        # FQN, and there is nothing honest to synthesise for a path that means two files.
        unknown_paths = [
            p for p in paths if not known_map.get(p) and p not in ambiguous_paths
        ]
        if unknown_paths:
            try:
                conv_list = await self._fetch_all_conventions(task.project_id)
            except GRPCError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.UNAVAILABLE,
                    f"graph.get_conventions failed: {exc.message or exc}",
                ) from exc
            for path in unknown_paths:
                synth = synthesize_fqn_candidates(task.project_id, path)
                name = file_basename(path)
                node_types = anticipated_node_types(path)
                for conv in conv_list:
                    bindings = conv.get("binding_conditions")
                    if not convention_matches_synthesised(
                        bindings, fqns=synth, name=name, node_types=node_types,
                    ):
                        continue
                    self._accumulate_convention(
                        applicable_acc, conv, path, provisional=True,
                    )

        # 7) Build the response.
        applicable = [
            ApplicableConvention(
                convention_fqn=v["convention_fqn"],
                name=v["name"],
                severity=v["severity"],
                description=v["description"],
                files=sorted(v["files"]),
                any_provisional=v["any_provisional"],
            )
            for v in applicable_acc.values()
        ]
        applicable.sort(key=lambda c: c.convention_fqn)

        # 7.5) EnrichTaskDiff v2 (T-WD-011) — compose smell-delta and
        #      impact summary from the graph.  Failures here downgrade
        #      to empty fields so a graph hiccup doesn't take the whole
        #      enrichment with it (the v1 surface — file_to_fqn +
        #      applicable_conventions — is the load-bearing one).
        #      The paths are the PROJECT's spellings of the files that were found: a problem row
        #      carries `file_path` as the graph stores it, and comparing it with what the machine
        #      sent answers zero for a file that has seven (the same arithmetic ADR-206 wrote down
        #      for `GetSmellsForPaths`). A path the graph does not hold contributes nothing here
        #      because nothing in the graph can be keyed by it.
        smells_delta, impact_summary, degraded = await self._compute_v2_extras(
            project_id=task.project_id,
            file_bindings=file_bindings,
            changed_paths=set(stored_paths.values()),
        )

        # 7.55) A path that means two files is a DECLARED non-answer, not an empty one. Without
        #       this the panel reads "no rule, no problem" for a file the graph holds twice —
        #       the same false clean bill the spelling defect used to produce.
        degraded.extend(
            {
                "kind": "ambiguous_path",
                "target": path,
                "detail": (
                    f"{path} names {len(candidates)} files in this project "
                    f"({', '.join(candidates)}), so no entity, convention or smell was read "
                    f"for it"
                ),
            }
            for path, candidates in sorted(ambiguous_paths.items())
        )

        # 7.6) A TRUNCATED diff is the other way this answer can be incomplete without
        #      looking it. Conventions were then checked against fewer files than the
        #      working tree holds, and every layer above — the panel, and
        #      `check_diff_conventions`, which an agent calls before committing — would
        #      read the rule list as covering the whole change.
        if diff_resp.untracked_omitted:
            degraded.append({
                "kind": "diff_truncated",
                "target": task.id,
                "detail": (
                    f"{diff_resp.untracked_omitted} untracked file(s) were omitted from "
                    f"the diff, so no convention was checked against them"
                ),
            })

        body = EnrichTaskDiffResponse(
            file_to_fqn=[] if late_not_modified else file_bindings,
            applicable_conventions=[] if late_not_modified else applicable,
            head_sha=diff_resp.head_sha,
            working_tree_hash=diff_resp.working_tree_hash,
            etag=enrichment_etag,
            not_modified=late_not_modified,
            smells_delta=[] if late_not_modified else smells_delta,
            impact_summary=ImpactSummary() if late_not_modified else impact_summary,
            # Carried even on the not-modified path: the body is suppressed because the
            # caller already HAS it, whereas a marker describes THIS read and the caller
            # has never seen it.
            degraded=_degraded_sources(degraded),
        )

        # 8) Always cache the FULL payload (not the suppressed shape)
        #    so the next reader gets the body.
        full_for_cache = EnrichTaskDiffResponse(
            file_to_fqn=file_bindings,
            applicable_conventions=applicable,
            head_sha=diff_resp.head_sha,
            working_tree_hash=diff_resp.working_tree_hash,
            etag=enrichment_etag,
            not_modified=False,
            smells_delta=smells_delta,
            impact_summary=impact_summary,
            degraded=_degraded_sources(degraded),
        )
        await self._cache.set_enrichment(enrichment_etag, full_for_cache)

        logger.info(
            "EnrichTaskDiff: served task=%s etag=%s files=%d conventions=%d "
            "smells_delta=%d impact_entities=%d not_modified=%s",
            task.id, enrichment_etag, len(file_bindings), len(applicable),
            len(smells_delta), impact_summary.affected_entities_count,
            late_not_modified,
        )
        return body

    async def watch_task_diff(
        self, watch_task_diff_request: WatchTaskDiffRequest,
    ) -> AsyncIterator[TaskDiffEvent]:
        """Stream push events for a single task (T-WD-010, ADR-034).

        Subscribes to the in-process :class:`TaskDiffEventBus`,
        which the NATS subscriber feeds from the ``task.diff_changed``
        subject the agent fires via ``AgentRpcRequest``.  Stream
        terminates when the caller cancels (gRPC client disconnect)
        or the service shuts down.
        """
        req = watch_task_diff_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_id is required",
            )
        async with self._event_bus.subscribe(req.task_id) as queue:
            while True:
                event = await queue.get()
                # Cache key the client should pass on its next pull —
                # post-eviction, the next GetTaskDiff call re-warms
                # this etag in Redis with the fresh body.
                etag = diff_cache_key(
                    event.task_id, event.head_sha, event.working_tree_hash,
                )
                yield TaskDiffEvent(
                    event_type="DIFF_CHANGED",
                    head_sha=event.head_sha,
                    working_tree_hash=event.working_tree_hash,
                    etag=etag,
                    at_unix_nanos=event.at_unix_nanos,
                )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _fetch_conventions_for_path(
        self, project_id: str, path: str, branch: str = "",
    ) -> list[dict[str, Any]]:
        """Wrapper around graph.GetConventionsForPath that decodes the
        ``DomainJsonResponse`` envelope into a Python list of dicts.

        ``branch`` is the TASK's branch, and a workspace task is on one by
        construction. graph-service resolves it into read layers (ADR-061
        B5.3.c) so a convention bound to an entity that exists only on this
        branch is delivered; the domain's ``_candidate_fqns`` was written
        waiting for "the callers that know the reader's branch", and this is
        one of them. Whether it narrows anything is the server's
        ``branch_scoped_reads`` lever, not this argument.

        Empty travels as empty on purpose: ``Task.branch`` is empty until
        CloneRepo resolves the tip on the VM, and a reader who cannot say
        where they stand is owed the base view rather than a guess.

        NOT covered here, and it is a different question: ``MapPathsToFqn``
        carries no branch at all, so whether a path counts as KNOWN is still
        decided against the BASE graph. A file that exists only on this
        branch therefore falls to the Phase 2 provisional matcher, which is
        the deliberate "honestly conservative" behaviour T-WD-006 recorded —
        this argument widens what Phase 1 finds for a path already in the
        graph, it does not move the phase boundary.

        That is a statement about LAYERS and never was one about SPELLING,
        though it read like one until 2026-10-16: ``MapPathsToFqn`` also
        compared the caller's path with ``:File.path`` literally, so a file
        sitting in the base graph all along counted as unknown whenever the
        project stores paths with a repository segment. It resolves through
        ``file_scope`` now, so a path from the repository root reaches a file
        stored as ``<repo>/…`` and Phase 1 answers for it.
        """
        graph = self._graph_stub_factory()
        resp = await graph.get_conventions_for_path(
            ConventionsForPathRequest(
                project_id=project_id, file_path=path, branch=branch,
            ),
        )
        return _parse_domain_json(resp)

    async def _fetch_all_conventions(
        self, project_id: str,
    ) -> list[dict[str, Any]]:
        """Wrapper around graph.GetConventions used for unknown-path
        Phase 2 matching.  Returns conventions WITH ``binding_conditions``
        as parsed dicts (the JSON envelope already round-trips them
        through ``_row_to_convention`` server-side)."""
        graph = self._graph_stub_factory()
        resp = await graph.get_conventions(
            ProjectRequest(project_id=project_id),
        )
        rows = _parse_domain_json(resp)
        # ``binding_conditions`` arrives as a Python dict already (server
        # already JSON-parsed it); keep enabled-only entries to match
        # what Phase 1's APPLIES_TO query filters by.
        return [c for c in rows if c.get("enabled", True)]

    # T-WD-011 — EnrichTaskDiff v2 — smell-delta + impact summary.
    # Capped to keep enrichment latency bounded even when the diff
    # touches many entities; impact in particular issues one RPC per
    # entity so unbounded fan-out would dominate the response time.
    _V2_IMPACT_FQN_CAP = 25

    async def _compute_v2_extras(
        self,
        *,
        project_id: str,
        file_bindings: list[FileFqnBinding],
        changed_paths: set[str],
    ) -> tuple[list[SmellDelta], ImpactSummary, list[dict[str, str]]]:
        """Build ``smells_delta`` + ``impact_summary`` from graph data, plus what failed.

        Smells are filtered to "touched scope": each row whose
        ``file_path`` is in the diff's changed paths OR whose
        ``entity_fqn`` is in the affected FQN set survives.  This is the
        MVP-shaped delta — it answers "what's wrong with the code you
        just touched", not "what did your diff add".  True before/after
        delta would require a per-push baseline snapshot, deferred until
        a real driver demands it.

        Impact aggregates dependents across the affected FQNs (capped
        at ``_V2_IMPACT_FQN_CAP`` to bound fan-out).  Failures on either
        graph call downgrade to empty values rather than failing the
        whole enrichment — the v1 surface is the load-bearing one — but they are
        DECLARED (AF-75).  An empty ``smells_delta`` otherwise reads as "nothing is
        wrong with the code you just touched", which is the answer this project
        forbids a failure from giving: an empty result is a fact everywhere else, so
        it must be a fact here too or say plainly that it is not.
        """
        affected_fqns: set[str] = set()
        for binding in file_bindings:
            if binding.provisional:
                continue
            for fqn in binding.fqns:
                if fqn:
                    affected_fqns.add(fqn)

        # One call awaits both AND collects their markers, so a section added here is
        # declared without anyone remembering to declare it.
        sections, degraded = await gather_sections(
            smells=self._compute_smells_delta(
                project_id=project_id,
                changed_paths=changed_paths,
                affected_fqns=affected_fqns,
            ),
            impact=self._compute_impact_summary(
                project_id=project_id,
                affected_fqns=affected_fqns,
            ),
        )
        return (
            cast("list[SmellDelta]", sections["smells"].entries),
            cast("ImpactSummary", sections["impact"].entries),
            degraded,
        )

    async def _compute_smells_delta(
        self,
        *,
        project_id: str,
        changed_paths: set[str],
        affected_fqns: set[str],
    ) -> Fetched[list[SmellDelta]]:
        # Nothing was touched, so nothing was left unread.
        if not changed_paths and not affected_fqns:
            return Fetched.ok([])
        graph = self._graph_stub_factory()
        try:
            resp = await graph.get_smells(ProjectRequest(project_id=project_id))
        # `Exception`, not `GRPCError`: a dead peer raises `ConnectionRefusedError`,
        # which the narrower clause let escape and take the WHOLE enrichment down —
        # the opposite of this method's stated fail-open contract, and a difference
        # from its sibling below that nothing declared.
        except Exception as exc:
            logger.warning(
                "EnrichTaskDiff v2: graph.get_smells failed (skipping smells_delta)",
                exc_info=True,
            )
            return Fetched(
                entries=[],
                degraded=degraded_marker("smells_delta", project_id, exc),
            )
        rows = _parse_domain_json(resp)
        out: list[SmellDelta] = []
        for row in rows:
            file_path = str(row.get("file_path") or "")
            entity_fqn = str(row.get("entity_fqn") or "")
            if (
                (file_path and file_path in changed_paths)
                or (entity_fqn and entity_fqn in affected_fqns)
            ):
                out.append(SmellDelta(
                    smell_type=str(row.get("type") or ""),
                    severity=str(row.get("severity") or ""),
                    description=str(row.get("description") or ""),
                    file_path=file_path,
                    entity_fqn=entity_fqn,
                ))
        return Fetched.ok(out)

    async def _compute_impact_summary(
        self,
        *,
        project_id: str,
        affected_fqns: set[str],
    ) -> Fetched[ImpactSummary]:
        # No entity was touched, so nothing was left unread.
        if not affected_fqns:
            return Fetched.ok(ImpactSummary())

        # Cap fan-out — sort for determinism so the same diff always
        # picks the same N entities (cache stability).
        sorted_fqns = sorted(affected_fqns)[: self._V2_IMPACT_FQN_CAP]

        # Parallel fetch (L2 in the 2026-05-02 review) — sequential
        # was up to N round trips per enrichment; gather collapses to
        # one round-trip latency.  ``return_exceptions=True`` keeps
        # the per-FQN fail-open semantics: one failure doesn't kill
        # the others, and the whole impact calc still returns a value.
        graph = self._graph_stub_factory()

        async def _fetch_one(fqn: str) -> object:
            return await graph.get_impact(
                ProjectEntityRequest(project_id=project_id, fqn=fqn),
            )

        results = await asyncio.gather(
            *(_fetch_one(fqn) for fqn in sorted_fqns),
            return_exceptions=True,
        )

        seen_dependents: set[str] = set()
        max_transitive = 0
        # A partial impact number is still a number, and an UNDERSTATED blast radius is
        # the direction that misleads: the caller reads "this change touches little".
        # So the first failure is remembered and declared, while the entities that did
        # answer still contribute.
        failure: tuple[str, BaseException] | None = None
        for fqn, resp in zip(sorted_fqns, results, strict=True):
            if isinstance(resp, BaseException):
                logger.warning(
                    "EnrichTaskDiff v2: graph.get_impact failed for %s "
                    "(skipping this entity's contribution)",
                    fqn, exc_info=resp,
                )
                if failure is None:
                    failure = (fqn, resp)
                continue
            # ``get_impact`` returns ONE entity per call, so the
            # envelope is a single dict (not a list).
            # ``_parse_domain_json`` is list-shaped and would collapse
            # this dict into a list of its first list value, losing
            # ``transitive_dependents_count``; decode the envelope
            # directly here instead.
            payload_text = getattr(resp, "json_payload", "") or ""
            try:
                payload = json.loads(payload_text) if payload_text else {}
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            for dep in payload.get("dependents") or []:
                dep_fqn = (dep or {}).get("fqn") if isinstance(dep, dict) else None
                if dep_fqn:
                    seen_dependents.add(str(dep_fqn))
            transitive = payload.get("transitive_dependents_count") or 0
            try:
                transitive_int = int(transitive)
            except (TypeError, ValueError):
                transitive_int = 0
            if transitive_int > max_transitive:
                max_transitive = transitive_int

        summary = ImpactSummary(
            affected_entities_count=len(sorted_fqns),
            total_dependent_count=len(seen_dependents),
            max_transitive_dependents=max_transitive,
        )
        if failure is not None:
            return Fetched(
                entries=summary,
                degraded=degraded_marker("impact_summary", *failure),
            )
        return Fetched.ok(summary)

    @staticmethod
    def _synth_fqns_fallback(project_id: str, path: str) -> list[str]:
        """Provisional FQN list surfaced in ``FileFqnBinding.fqns`` for
        unknown paths so the UI has something to show even when the
        graph hasn't ingested the file yet."""
        return synthesize_fqn_candidates(project_id, path)

    @staticmethod
    def _accumulate_convention(
        acc: dict[str, dict[str, Any]],
        conv: dict[str, Any],
        path: str,
        *,
        provisional: bool,
    ) -> None:
        """Dedup by convention FQN, accumulate file paths + provisional flag."""
        fqn = conv.get("fqn") or conv.get("convention_fqn") or ""
        if not fqn:
            return
        entry = acc.get(fqn)
        if entry is None:
            entry = {
                "convention_fqn": fqn,
                "name": conv.get("name", ""),
                "severity": conv.get("severity", "should"),
                "description": conv.get("description", ""),
                "files": set(),
                "any_provisional": False,
            }
            acc[fqn] = entry
        entry["files"].add(path)
        if provisional:
            entry["any_provisional"] = True

    async def _fetch_task(self, task_id: str) -> Task:
        stub = self._state_stub_factory()
        try:
            resp = await stub.get_task(GetTaskRequest(task_id=task_id))
        except GRPCError as exc:
            if exc.status == grpclib.const.Status.NOT_FOUND:
                raise grpclib.GRPCError(
                    grpclib.const.Status.NOT_FOUND,
                    f"task {task_id} not found",
                ) from exc
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                f"state-service get_task failed: {exc.message or exc}",
            ) from exc
        return resp.task
