"""Telemetry endpoints — a thin proxy, and to whichever service owns the answer.

The session feed is served by rag-service rather than telemetry-service: its rows carry
hashed addresses and the names they stand for live in the graph, so the answer is a join of
two services, and joining is what "No smart API gateway" keeps out of here. What stays here
is this gateway's own work — the tenant lens, and who may read which project's titles.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

import httpx
from ai_council_proto.ai_council.common.v1 import Pagination, Timestamp
from ai_council_proto.ai_council.rag.v1 import (
    GetKnowledgeAccessReportRequest,
    GetSessionFeedRequest,
    ResolvedKnowledgeAddress,
)
from ai_council_proto.ai_council.telemetry.v1 import (
    ClientHookEventType,
    GetAbComparisonRequest,
    GetCheckpointOutcomesRequest,
    GetSlowestToolsRequest,
    GetToolUsageRequest,
    GetWorkflowFunnelRequest,
    LinkClientSessionRequest,
    ListActiveSessionsRequest,
    RecordClientHookEventRequest,
    SelectSessionCitedFilesRequest,
)
from ai_council_proto.event_clock import now_timestamp, timestamp_from_epoch_ms
from ai_council_shared.hook_events import (
    client_postable_event_types,
    required_payload_keys_for,
)
from ai_council_shared.telemetry.render_report import delivery_counts
from ai_council_shared.tenant_scope import (
    TenantScope,
    company_filter,
    scope_every_company,
    scope_for_company,
)
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError
from prometheus_client import Counter
from pydantic import BaseModel

from api_gateway.dependencies import (
    enforce_project_permission,
    may_list_across_companies,
)
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.message_projection import project_message
from api_gateway.telemetry_delivery import sanitise_client_payload

logger = logging.getLogger(__name__)

hook_failures_total = Counter(
    "ai_council_hook_failures_total",
    "Client-side Claude Code hook failures (read-path retry exhaustion).",
    ["hook", "reason"],
)

router = APIRouter(prefix="/api/v1/telemetry", tags=["telemetry"])


def _ts_from_float(value: float | None) -> Timestamp:
    """Convert a Unix timestamp float to a proto Timestamp.

    Returns an empty Timestamp (seconds=0) when the input is None —
    betterproto pydantic dataclasses don't accept None for message fields.
    """
    if value is None:
        return Timestamp()
    return Timestamp(seconds=int(value), nanos=0)


def _ts_to_float(ts: object) -> float:
    """Extract seconds from a proto Timestamp as float."""
    seconds = getattr(ts, "seconds", 0) or 0
    nanos = getattr(ts, "nanos", 0) or 0
    return float(seconds) + nanos / 1e9


def _tenant_scope(request: Request) -> TenantScope | None:
    """Resolve the telemetry tenant lens for the caller (ADR-041 phase 7.4, ADR-065).

    Returns the scope, or ``None`` meaning **refuse** — answer empty without
    calling telemetry-service.

    - platform admin → a cross-tenant pass: MCP Live spans every company.
    - member with an active company → that company only.
    - member without an active company → ``None``, fail-closed.

    "May this caller span tenants" is asked of ``may_list_across_companies``
    rather than re-decided here. It used to be an inline ``user_role == "admin"``
    — a second copy of a rule that lives in ``dependencies.py``, and two copies
    of one authority rule are two things that can drift apart.

    The wide lens is the DEFAULT here while ``GET /projects`` makes an admin ask
    for it (``?all_companies=true``). That disagreement was AF-85, and it is now
    a decision rather than an open question -- ADR-041, addendum F7.4-rev: the
    project list answers "what does the company I am working in have", this
    answers "is this INSTALLATION healthy", and narrowing it to the active
    company would remove the installation view with no other surface carrying it
    (the ``admin-observability-lives-in-the-council-ui`` MUST).

    The company switcher is therefore inert here **only for a platform admin** --
    exactly the role the installation view belongs to. A member still gets their
    active company, and no active company still refuses.

    Held by ``tests/unit/api_gateway/test_two_tenant_lenses_are_a_decision.py``,
    which fails if either lens changes side without the ADR changing with it.
    """
    if may_list_across_companies(request):
        return scope_every_company()
    company_id = getattr(request.state, "company_id", "") or ""
    return scope_for_company(company_id) if company_id else None


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/scope
# ---------------------------------------------------------------------------


@router.get("/scope")
async def get_applied_lens(request: Request) -> dict[str, object]:
    """Which tenant lens this screen is being read through (AF-383).

    AF-85 decided that `/telemetry/*` answers "is this INSTALLATION healthy", so
    a platform admin gets the wide lens by default and the company switcher is
    inert for them. Correct, and the screen said nothing about it: switching
    company changed nothing, with no explanation on the page. That is the class
    this project forbids one layer down -- an inability of the filter reaching
    the reader as a fact about the subject -- arriving here as a CAPABILITY
    nobody is told about, which misleads exactly as much.

    It reports the scope `_tenant_scope` RESOLVED, not a second opinion about who
    the caller is. The same function, on the same request, is what the panels of
    this page pass to telemetry-service, so the caption cannot name a lens they
    did not apply. Re-asking `may_list_across_companies` here would re-create the
    inline `user_role == "admin"` copy that AF-85 removed: two copies of one
    authority rule are two things that can drift, and the one on the caption
    would drift silently, because a wrong caption still renders.

    The refusal case earns its own value rather than an empty body. A member with
    no active company gets empty panels from every route on this screen, and
    empty with nothing beside it reads as "this installation has no telemetry" --
    a failure handed to the reader as a fact.

    NOT extended to `/telemetry/knowledge-access`, which carries a different
    warrant (AF-86): it authorises ONE project and reads that project's rows
    whole, so its wide lens means "all of this project" and a caption saying "the
    whole installation" would be false. That panel lives on the project's
    Knowledge page, not on this screen.

    No `response_model`, matching every other route in this file, so nothing
    between this dict and the reader can drop a key. Anyone adding one later owes
    it both fields (`A field the producer returns must be declared at every
    hop`).

    Held by `tests/unit/api_gateway/routes/test_the_telemetry_lens_names_itself.py`,
    whose control asserts the three cases produce three DIFFERENT answers: a
    caption reading the same in all of them satisfies each case singly and tells
    the reader nothing.
    """
    scope = _tenant_scope(request)
    if scope is None:
        return {"lens": "refused", "company_id": None}
    # `company_filter` is the one reader of the oneof, and `None` out of it is
    # reachable ONLY through an explicit `all_companies` -- which is what makes
    # this a fact about the lens rather than a guess about the role.
    company_id = company_filter(scope)
    if company_id is None:
        return {"lens": "installation", "company_id": None}
    return {"lens": "company", "company_id": company_id}


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/sessions
# ---------------------------------------------------------------------------


@router.get("/sessions")
async def list_active_sessions(
    request: Request,
    project_id: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict:
    """List currently active agent sessions.

    Idempotent read; the MCP-Live UI page polls this every ~1-2 s, so
    a single telemetry-service restart blip would otherwise flash a
    503 in the table. Wrapped with bounded transport retry.
    """
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        return {
            "sessions": [],
            "pagination": {"total": 0, "page": page, "page_size": page_size},
        }
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.telemetry.list_active_sessions(
                ListActiveSessionsRequest(
                    project_id=project_id or "",
                    scope=scope,
                    pagination=Pagination(page=page, page_size=page_size),
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("ListActiveSessions gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "sessions": [
            {
                "session_id": s.session_id,
                "project_id": s.project_id,
                "user_id": s.user_id,
                "client_name": s.client_name,
                "started_at": _ts_to_float(s.started_at),
                "last_activity_at": _ts_to_float(s.last_activity_at),
                "tool_calls_so_far": s.tool_calls_so_far,
                "edited_files_count": s.edited_files_count,
                "latency_p50_ms": s.latency_p50_ms,
                "latency_p95_ms": s.latency_p95_ms,
                "latency_max_ms": s.latency_max_ms,
                "user_name": s.user_name or None,
                # Named explicitly because pydantic drops what this projection does
                # not list, with no error and no failing test — four fields have
                # already died on this hop. It is the row's OWN figure: the gaps
                # overlapping this session's span, not a company-wide total (AF-371).
                "dropped_events": s.dropped_events,
            }
            for s in resp.sessions
        ],
        "pagination": {
            "total": resp.pagination.total if resp.pagination else 0,
            "page": resp.pagination.page if resp.pagination else page,
            "page_size": resp.pagination.page_size if resp.pagination else page_size,
        },
    }


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/sessions/{session_id}/timeline
# ---------------------------------------------------------------------------


@router.get("/sessions/{session_id}/timeline")
async def get_session_timeline(
    request: Request,
    session_id: str,
    limit: int = 0,
    before: str = "",
    after: str = "",
) -> dict:
    """One PAGE of a session's feed: tool calls, hook events and the entries they name.

    Idempotent read; the open panel polls it — wrapped with bounded transport retry.

    The three paging parameters are forwarded untouched. The page size has a default and a
    cap, and both belong to telemetry-service, which does the reading: a second cap here
    would be a second answer to one question, and the two would drift. `before` walks
    backwards from the end of the feed, `after` brings only what is new — which is what the
    poll of an open page asks for, so a feed already on screen costs almost nothing to keep
    current. A cursor neither side can read comes back as a 400 through the status table.
    """
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        # Every key this route can answer with is named here too. This branch builds its
        # own dict, so it is exactly where a key stops existing — and a reader that finds
        # `gaps` missing rather than empty cannot tell a session with no recorded loss
        # from a shape it does not recognise, which on this surface means guessing
        # "nothing was lost".
        return {
            "session_id": session_id, "entries": [], "gaps": [],
            "names": [], "vanished": [], "unresolvable_kind": [], "withheld": [],
            "older_cursor": "", "newer_cursor": "", "total_entries": 0,
        }
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.rag.get_session_feed(
                GetSessionFeedRequest(
                    session_id=session_id,
                    scope=scope,
                    limit=limit,
                    before=before,
                    after=after,
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("GetSessionFeed gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    names, withheld = await _names_this_caller_may_read(
        request, resp.names, list(resp.projects),
    )
    return {
        "session_id": resp.session_id,
        "entries": [
            {
                "at": _ts_to_float(e.at),
                "kind": e.kind,
                "label": e.label,
                "duration_ms": e.duration_ms,
                "success": e.success,
                "attributes": dict(e.attributes) if e.attributes else {},
                # Which attributes hold addresses the feed can resolve to names. Declared
                # on this hop too: a field the producer returns and the edge drops is the
                # defect AM-10.1 named, and this one decides whether a row shows a title
                # or a digest.
                "address_keys": list(e.address_keys),
                # And where this row sits in the session's order: the reader asks for the
                # page before or after it by this, and tells two rows of one instant apart
                # by it. Dropped here, a page is the last page a reader can ever see.
                "cursor": e.cursor,
            }
            for e in resp.entries
        ],
        # Deliberately NOT folded into `entries`: everything walking that list counts
        # things that HAPPENED, so a gap among them would be counted as an event —
        # the exact inversion this field exists to prevent. The INTERVALS travel, not
        # a total, because a number in a corner cannot say WHERE the feed paused.
        "gaps": [
            {
                "first_at": _ts_to_float(g.first_at),
                "last_at": _ts_to_float(g.last_at),
                "event_count": g.event_count,
                "reason": g.reason,
            }
            for g in resp.gaps
        ],
        # The names arrive WITH the rows, one per distinct address (ADR-205, amendment
        # 2026-10-15). Before that the page asked a second endpoint for them and the
        # reader watched the feed redraw itself seconds later.
        "names": names,
        "vanished": list(resp.vanished),
        "unresolvable_kind": list(resp.unresolvable_kind),
        "withheld": withheld,
        # What this page is a part of. An empty cursor means there is nothing further that
        # way — never "ask again without one", which answers with the newest page and reads
        # to the caller as the page they asked for.
        "older_cursor": resp.older_cursor,
        "newer_cursor": resp.newer_cursor,
        "total_entries": resp.total_entries,
    }


async def _names_this_caller_may_read(
    request: Request,
    named: Iterable[ResolvedKnowledgeAddress],
    projects: list[str],
) -> tuple[list[dict], list[dict]]:
    """Keep the names of projects this caller may read; say why about the rest.

    Authorisation is the gateway's own work, and it stays here even though the join moved
    to rag-service: a title is project content, and the resolver answers for the PROJECT
    rather than for a person (it reads the candidate lists with no caller, as the most-read
    panel does). Before this route carried names, the same check guarded the separate
    resolver endpoint per project; the guarantee is unchanged, only its place.

    The refusals are told apart because their readers are different people: a project that
    no longer exists is nobody's to fix, a missing grant is an administrator's, and both
    read as a bare digest if the feed says neither.
    """
    # EVERY project the feed names, not only the ones that produced a title. A deleted
    # project resolves nothing, so judging the resolved names alone would leave its addresses
    # with no verdict at all — and the feed would then print "no longer in the base" for
    # them, blaming the entry for the project's absence.
    verdicts = {
        project_id: await _may_read_knowledge_of(request, project_id)
        for project_id in projects
    }
    kept: list[dict] = []
    for item in named:
        project_id, _, _ = item.address.partition("::")
        # Asked once per PROJECT. `setdefault(key, await …)` would look right and ask once
        # per NAME, because Python evaluates the default before the lookup: measured at 1 015
        # names, that was 1 015 authorisation round trips and ~10 s on one feed.
        if project_id not in verdicts:
            verdicts[project_id] = await _may_read_knowledge_of(request, project_id)
        if verdicts[project_id]:
            continue
        kept.append(
            {
                "address": item.address,
                "fqn": item.fqn,
                "title": item.title,
                "type": item.type,
                "kind": item.kind,
            },
        )
    return kept, [
        {"project_id": project_id, "reason": reason}
        for project_id, reason in verdicts.items()
        if reason
    ]


async def _may_read_knowledge_of(request: Request, project_id: str) -> str:
    """Empty when the caller may read this project's titles; otherwise the cause in words.

    The same call the resolver endpoint used to make, with its refusal READ instead of
    raised: one project of a feed being unreadable must not cost the feed its other names —
    the defect measured on session `760c812d`, where one deleted project blanked every name
    on 1 345 rows.
    """
    try:
        await enforce_project_permission(
            request, project_id, feature="knowledge", action="view",
        )
    except HTTPException as refusal:
        if refusal.status_code == status.HTTP_404_NOT_FOUND:
            # Its rows stay in telemetry after the project is deleted; nobody is going to
            # fix this, and the operator should read it as history rather than a fault.
            return "project no longer exists"
        if refusal.status_code == status.HTTP_403_FORBIDDEN:
            return "no access to this project — an administrator can grant it"
        return str(refusal.detail) or "not resolved"
    return ""


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/funnel
# ---------------------------------------------------------------------------


@router.get("/funnel")
async def get_workflow_funnel(
    request: Request,
    project_id: str | None = Query(None),
    from_ts: float | None = Query(None, alias="from"),
    to_ts: float | None = Query(None, alias="to"),
    experiment_id: str | None = Query(None),
    cohort: str | None = Query(None),
) -> dict:
    """Get workflow funnel analytics.

    Idempotent read; wrapped with bounded transport retry.
    """
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        # Same SHAPE as the answered branch: a reader that finds `dropped_events`
        # missing rather than zero cannot tell a clean window from a payload it does
        # not recognise, and this is the branch that builds its dict by hand.
        return {"total_sessions": 0, "steps": [], "dropped_events": 0}
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.telemetry.get_workflow_funnel(
                GetWorkflowFunnelRequest(
                    project_id=project_id or "",
                    scope=scope,
                    from_=_ts_from_float(from_ts),
                    to=_ts_from_float(to_ts),
                    experiment_id=experiment_id or "",
                    cohort=cohort or "",
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("GetWorkflowFunnel gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "total_sessions": resp.total_sessions,
        "steps": [
            {
                "name": s.name,
                "reached_count": s.reached_count,
                "conversion_from_previous": s.conversion_from_previous,
            }
            for s in resp.steps
        ],
        # The funnel's only statement about how complete its own counts are (AF-371).
        # This projection names its keys by hand, and pydantic drops what is not named
        # — silently. Four fields have already died on exactly this hop.
        "dropped_events": resp.dropped_events,
    }


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/ab-comparison
# ---------------------------------------------------------------------------


@router.get("/ab-comparison")
async def get_ab_comparison(
    request: Request,
    experiment_id: str = Query(...),
    metric_name: str = Query(...),
    from_ts: float | None = Query(None, alias="from"),
    to_ts: float | None = Query(None, alias="to"),
) -> dict:
    """Get A/B cohort comparison for an experiment.

    Idempotent read; wrapped with bounded transport retry.
    """
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        return {
            "experiment_id": experiment_id, "metric_name": metric_name,
            "cohort_a": None, "cohort_b": None, "test_statistic": 0.0,
            "p_value": 0.0, "is_significant": False, "test_method": "",
        }
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.telemetry.get_ab_comparison(
                GetAbComparisonRequest(
                    experiment_id=experiment_id,
                    metric_name=metric_name,
                    scope=scope,
                    from_=_ts_from_float(from_ts),
                    to=_ts_from_float(to_ts),
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("GetAbComparison gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    def _cohort_dict(c: object) -> dict:
        return {
            "cohort": getattr(c, "cohort", ""),
            "n": getattr(c, "n", 0),
            "mean": getattr(c, "mean", 0.0),
            "median": getattr(c, "median", 0.0),
            "ci_low": getattr(c, "ci_low", 0.0),
            "ci_high": getattr(c, "ci_high", 0.0),
        }

    return {
        "experiment_id": resp.experiment_id,
        "metric_name": resp.metric_name,
        "cohort_a": _cohort_dict(resp.cohort_a) if resp.cohort_a else None,
        "cohort_b": _cohort_dict(resp.cohort_b) if resp.cohort_b else None,
        "test_statistic": resp.test_statistic,
        "p_value": resp.p_value,
        "is_significant": resp.is_significant,
        "test_method": resp.test_method,
    }


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/slowest-tools
# ---------------------------------------------------------------------------


@router.get("/slowest-tools")
async def get_slowest_tools(
    request: Request,
    project_id: str | None = Query(None),
    limit: int = Query(5, ge=1, le=20),
) -> dict:
    """Top-N slowest MCP tools by p95 latency over the last 24h.

    Idempotent read; UI MCP-Live page polls — wrapped with bounded
    transport retry.
    """
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        return {"tools": []}
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.telemetry.get_slowest_tools(
                GetSlowestToolsRequest(
                    project_id=project_id or "",
                    scope=scope,
                    limit=limit,
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("GetSlowestTools gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "tools": [
            {
                "tool_name": t.tool_name,
                "latency_p95_ms": t.latency_p95_ms,
                "call_count": t.call_count,
            }
            for t in resp.tools
        ],
        "window_hours": 24,
        # Coverage for the list above, over the same 24h (AF-371). Declared here
        # because a key the producer returns and a schema does not name is dropped
        # silently — and this one qualifies an ABSENCE, which nothing else can.
        "dropped_events": resp.dropped_events,
    }


@router.get("/completion-checkpoint")
async def get_completion_checkpoint(
    request: Request,
    window_days: int = Query(30, ge=1, le=365),
) -> dict:
    """How often the completion checkpoint reached the agent, and how often it did not.

    Both counts, never a rate: with no checkpoint in the window there is nothing to divide, and
    the panel renders that as an em dash rather than 0 % (`A metric that cannot be computed says
    so, and never reports zero`). A caller who may not read any tenant gets the shape with
    nothing in it and `measured: false`, so "nobody was asked" cannot read as "nothing failed".
    """
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        return {"delivered": 0, "missed": 0, "window_days": window_days, "measured": False}
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.telemetry.get_checkpoint_outcomes(
                GetCheckpointOutcomesRequest(scope=scope, window_days=window_days),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("GetCheckpointOutcomes gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "delivered": resp.delivered,
        "missed": resp.missed,
        "window_days": resp.window_days,
        # The reader was ASKED, whatever the counts are: a zero sum then means no checkpoint
        # fired in this window, which is a fact rather than a gap.
        "measured": True,
    }


@router.get("/tool-usage")
async def get_tool_usage(
    request: Request,
    project_id: str | None = Query(None),
    window_days: int = Query(30, ge=1, le=365),
    # Kinds of run to count (`?run_kinds=job&run_kinds=chat`); none = every call. Passed on as
    # given: telemetry-service owns the vocabulary and refuses a value outside it (400).
    run_kinds: list[str] = Query(default=[]),  # noqa: B008 — FastAPI dep injection idiom
) -> dict:
    """Per-tool usage incl. never-called tools (adoption diagnostics, A4)."""
    grpc_pool = request.app.state.grpc_pool
    scope = _tenant_scope(request)
    if scope is None:
        return {"tools": [], "window_days": window_days}
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.telemetry.get_tool_usage(
                GetToolUsageRequest(
                    project_id=project_id or "",
                    scope=scope,
                    window_days=window_days,
                    run_kinds=list(run_kinds),
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("GetToolUsage gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    # EVERY field of the contract, derived from the message rather than listed — the envelope,
    # its repeated rows and their nested messages alike (`api_gateway.message_projection`).
    #
    # This projection was hand-written twice and lost fields both times: the response-quality
    # counters (AM-2.1 / AM-7.2 — the panel said "no measured answers" over 2 655 of them), then
    # `search_quality_frozen_days` (AF-192) one level up, where the envelope's keys were still
    # listed. Nothing here names a field any more, so the per-kind counts and the causes of the
    # unattributed calls (migration 024) cross this hop because they are in the message.
    #
    # The dataclass attributes are read rather than `to_dict()`: betterproto follows protobuf's
    # JSON mapping and renders int64 as a STRING, which turns a UI comparison into string
    # arithmetic.
    return project_message(resp)


# ---------------------------------------------------------------------------
# POST /api/v1/telemetry/hook-events
# ---------------------------------------------------------------------------

# What a client may post, derived from the origin declared on each event type
# (AF-25). This was a hand-picked subset of five, and the two it left out —
# `user_data_deleted` and `knowledge_delivered` — were the two that MUST stay out:
# the first would let a caller forge a record that a user's data was erased, the
# second would let anyone inflate the delivery aggregate the product is measured by.
# That was true and written down nowhere. Deriving it makes the exclusions a
# declaration, and makes the safe answer the default: a new event type is refused
# here until somebody says it is client-originable.
_EVENT_TYPE_MAP: dict[str, ClientHookEventType] = client_postable_event_types()


class HookEventBody(BaseModel):
    """Request body for recording a client hook event."""

    session_id: str
    event_type: str
    payload: dict[str, str] | None = None
    # When the hook FIRED, by the hook's own clock (AF-93). Optional because a hook
    # installed before this field existed is still emitting real work, and refusing it
    # would lose events to a version skew the user cannot see. Absent, the event is
    # stored with `clock_source='receipt'` — never as a client time this route made up,
    # which is what stamping `int(time.time())` here amounted to for 40 011 rows.
    occurred_at_ms: int | None = None


@router.post("/hook-events")
async def record_hook_event(
    request: Request,
    body: HookEventBody,
) -> dict:
    """Record a client-side hook event (file read/edit, session boundary, etc.)."""
    proto_type = _EVENT_TYPE_MAP.get(body.event_type)
    if proto_type is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown event_type '{body.event_type}'. "
            f"Valid types: {', '.join(sorted(_EVENT_TYPE_MAP))}",
        )

    # The whole identity, not a fragment of it. Authenticating this request
    # already resolved the caller, so every field below is free — and a
    # SESSION_START event is what creates the agent_session row for an
    # interactive client, so anything dropped here is absent from that session
    # permanently. Forwarding user_id alone left the sessions list with a UUID
    # and no name (it then displayed the CLIENT under a "User" heading) and left
    # company_id NULL, which is the tenant scope every read path filters on.
    user_id: str = getattr(request.state, "user_id", "")
    user_name: str = getattr(request.state, "user_email", "") or ""
    company_id: str = getattr(request.state, "company_id", "") or ""

    # Sanitised FIRST, then judged — a value the identifier rule refuses arrives here as
    # an empty string, which is exactly how the 2026-10-14 defect looked: the hook sent the
    # short fqn, every row landed with `recalled: ""` under a 200, and one of them is still
    # in the stand's telemetry. Judged before the sanitiser, that row passes again.
    payload = sanitise_client_payload(body.event_type, body.payload)
    missing = [key for key in required_payload_keys_for(body.event_type) if not payload.get(key)]
    if missing:
        # A row this type cannot mean anything without is refused rather than stored: an
        # empty one is not "nothing was recalled" — this event is only filed when a hint
        # went out — it is a value destroyed on the way, and the store cannot tell the two
        # apart afterwards. The sender is a fire-and-forget hook, so the cause has to be in
        # the answer it logs: the hook program's detached sender keeps the status and this text
        # in its side log (`ai-council-telemetry-hook.log`). Logged HERE as well as answered,
        # because a hook older than HK-3.1 sent through `curl -sf`, whose `-f` dropped the body
        # of an error response, and an operator wondering why a hook stopped recording reads
        # the gateway's log, not the developer's machine.
        logger.warning(
            "Refused client hook event '%s' from session %s: empty %s",
            body.event_type, body.session_id, ", ".join(sorted(missing)),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"'{body.event_type}' carries nothing in: {', '.join(sorted(missing))}. "
                "An event of this type without them says nothing a reader could act on. "
                "An address is emptied here when it is not a project-scoped FQN "
                "(`<project_id>::knowledge/<type>/<tail>`) — send the full form."
            ),
        )

    grpc_pool = request.app.state.grpc_pool
    try:
        await grpc_pool.telemetry.record_client_hook_event(
            RecordClientHookEventRequest(
                session_id=body.session_id,
                user_id=user_id,
                user_name=user_name,
                company_id=company_id,
                event_type=proto_type,
                occurred_at=timestamp_from_epoch_ms(body.occurred_at_ms),
                # The client is untrusted input, and `knowledge_rendered` names entries
                # by FQN — whose tail is a title slug, which is project content this
                # table may never hold (AM-2.2). Sanitised above, at the one door every
                # client hook event comes through, and driven by the vocabulary rather
                # than by a branch on the type: a per-type branch in this route is a
                # registry the author of event type N+1 does not open.
                payload=payload,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("RecordClientHookEvent gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {"status": "accepted"}


# ---------------------------------------------------------------------------
# POST /api/v1/telemetry/hook-failure
# ---------------------------------------------------------------------------


class HookFailureBody(BaseModel):
    """Best-effort beacon from a Claude Code hook that exhausted its retries."""

    hook: str
    reason: str


@router.post("/hook-failure")
async def record_hook_failure(body: HookFailureBody) -> dict:
    """Increment the ``ai_council_hook_failures_total`` Prometheus counter.

    Hooks call this when ``hook_curl_with_retry`` fails after all retries.
    The endpoint never blocks the hook (caller uses --max-time 1) and never
    persists the event — Prometheus is the single source of truth for hook
    health. Returns 202 unconditionally so noisy clients can't poison the
    gateway's error budget.
    """
    safe_hook = (body.hook or "unknown")[:64]
    safe_reason = (body.reason or "unknown")[:64]
    hook_failures_total.labels(hook=safe_hook, reason=safe_reason).inc()
    return {"status": "accepted"}


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/config — proxy to mcp-server /config
# ---------------------------------------------------------------------------


@router.get("/config")
async def get_mcp_config(request: Request) -> dict:
    """Get current MCP server configuration (profile, modes, active tools).

    Proxies to the mcp-server's ``/config`` Starlette route via HTTP.
    """
    mcp_address = getattr(request.app.state, "mcp_server_url", None) or "http://mcp-server:8080"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{mcp_address}/config")
            resp.raise_for_status()
            return resp.json()
    except Exception as exc:
        logger.warning("Failed to fetch MCP config: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MCP server config unavailable",
        ) from exc


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/knowledge-access — which entries agents actually read
# ---------------------------------------------------------------------------


@router.get("/knowledge-access")
async def get_knowledge_access(
    request: Request,
    project_id: str = Query(...),
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    """Most-read knowledge entries for a project (AM-2.3.b-2, AF-86).

    A thin proxy, deliberately: the report joins telemetry counts with graph
    titles, and that composition lives in rag-service because "No smart API
    gateway" keeps business logic out of here.

    ## Why this route is gated differently from its neighbours in this file

    ADR-041 phase 3.3.a classifies `/telemetry/*` as **collection endpoints that take
    no `project_id`** — sessions, funnel, A/B — and scopes them by the caller's
    active company, because there is no project to authorise against. This route
    was added later into the same file and is NOT one of those: it names a
    project. It inherited the collection treatment by ADDRESS rather than by
    argument, and that is the whole defect.

    Two consequences, measured on the live stand 2026-08-26:

    * **The lens hid the project's own reads.** `knowledge_access_daily` stamps
      the company of whoever DID the reading. 1827 of 1905 aggregate entries carry
      a reader company different from the project's own — every one of them a
      project of company `…0001` read by agents of `…00aa`. So a member of the
      company that OWNS `ai_council` saw 1 entry of 1618, and the panel read as
      "nobody reads this project's knowledge".
    * **The protection was accidental.** The tenant lens was the only thing
      standing between a caller and another project's report, and it stops a
      caller only when their company happens not to have read that project.

    So the authorisation is now the PROJECT — `enforce_project_permission`
    resolves it and answers 404 for a missing or cross-company one, before any
    permission check — and the rows are then read whole. `scope_every_company()`
    stays the single greppable producer of the wide lens (ADR-065): it is
    deliberate here, and what justifies it is the gate one line above.

    The report names no other tenant: it returns this project's own entries with
    their read counts. "How often was THIS project's knowledge read" is the
    question the panel asks, and the reader's company was never part of it.
    """
    # FIRST, on its own line, before anything else is touched. `require_project_permission`
    # is the route-dependency form and reads the id from a PATH parameter; this route
    # carries it as a query parameter, so it calls the shared core that helper's own
    # docstring names for exactly that case. Same resolution, same existence-hiding 404,
    # same permission check.
    await enforce_project_permission(
        request, project_id, feature="knowledge", action="view",
    )

    # The gate has resolved and authorised the project; the aggregate rows are keyed by
    # an identifier that begins with the project id, so the project filter is what
    # narrows them. Filtering AGAIN by the caller's company would subtract reads of THIS
    # project performed by agents elsewhere — see the docstring.
    scope = scope_every_company()

    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.rag.get_knowledge_access_report(
                GetKnowledgeAccessReportRequest(
                    project_id=project_id,
                    scope=scope,
                    limit=limit,
                ),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "items": [
            {
                "fqn": item.fqn,
                "title": item.title,
                "type": item.type,
                "access_count": item.access_count,
                "last_at": _ts_to_float(item.last_at),
                # The counts behind that total: which channel delivered the entry, and
                # what the client reported doing with the hook half. Spread rather than
                # listed -- this dict is the edge where `days_with_lost_events` was lost
                # once already (AF-371), and a key nobody types is a key nobody misses.
                **delivery_counts(item),
            }
            for item in resp.items
        ],
        # Counts whose entry is gone. Reported rather than hidden: the aggregate
        # outlives its subject by design, so this is a fact about reading, not an
        # error — and dropping it would quietly under-report activity.
        "vanished_count": resp.vanished_count,
        "vanished_access_count": resp.vanished_access_count,
        # Reads that named a CONVENTION rather than a knowledge entry. A different
        # fact from the one above, and the larger of the two here: 7 856 of the
        # 12 136 unresolved reads on this install (2026-09-09). They belong to
        # material this panel does not rank, so they are counted rather than listed
        # — but omitting them entirely is how a fifth of the channel's traffic stops
        # existing for the reader.
        "not_knowledge_count": resp.not_knowledge_count,
        "not_knowledge_access_count": resp.not_knowledge_access_count,
        # How many days of this aggregate can no longer be recomputed: their raw
        # events are gone, so the numbers are correct as of the last reconcile and
        # unrepairable afterwards (AF-89). Declared on this hop too — a field the
        # producer returns and the edge drops is the defect AM-10.1 named.
        "frozen_days": resp.frozen_days,
        # The SECOND coverage figure, and a DIFFERENT loss from the one above: a
        # recorded ingest gap overlaps these days, so the reconciler counted less
        # than happened and no repair recovers it — those events never arrived
        # (AF-371). Days rather than events because the gap ledger records no event
        # kind, so the number of missing knowledge reads is not computable at all.
        "days_with_lost_events": resp.days_with_lost_events,
        # The THIRD coverage fact, and the only one whose absence is the message:
        # `null` means no client on this installation has ever reported a render, so
        # every delivery is unreportable for want of a reporter rather than for want
        # of a report. `_ts_to_float` cannot express that — an unset proto Timestamp
        # is a message whose seconds are 0, and 0.0 here would name 1970 as the day
        # reporting began, turning "never worked" into "has worked since the epoch".
        "reports_since": (
            _ts_to_float(resp.reports_since)
            if resp.reports_since and resp.reports_since.seconds
            else None
        ),
    }


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/sessions/{session_id}/cited-files
# ---------------------------------------------------------------------------


@router.get("/sessions/{session_id}/cited-files")
async def select_session_cited_files(
    request: Request,
    session_id: str,
    since: float | None = Query(
        None,
        description=(
            "Unix seconds. Start of the window, exclusive — the caller passes the moment of "
            "its previous store_knowledge in this session so each entry cites the work it "
            "describes. Omitted, the window starts when the session did."
        ),
    ),
    before: float | None = Query(
        None, description="Unix seconds. End of the window, exclusive.",
    ),
    limit: int = Query(0, ge=0, le=200, description="0 uses the server's own cap."),
) -> dict:
    """Which files this session worked on, reduced to what a knowledge entry should cite.

    Thin proxy to telemetry-service SelectSessionCitedFiles. Read by the
    `knowledge-provenance` hook, which knows the CLIENT session id — the one hook events are
    filed under, which is a different namespace from the `mcp-session-id` the MCP transport
    uses, so mcp-server cannot ask this question itself.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.telemetry.select_session_cited_files(
            SelectSessionCitedFilesRequest(
                session_id=session_id,
                since=_ts_from_float(since),
                before=_ts_from_float(before),
                limit=limit,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("SelectSessionCitedFiles gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "cited_files": list(resp.cited_files),
        # Which channel answered, so a caller can tell a research session's citations from
        # one that changed code. Empty means the window held nothing usable.
        "source": resp.source,
        "edited_available": resp.edited_available,
        "read_available": resp.read_available,
    }


# ---------------------------------------------------------------------------
# POST /api/v1/telemetry/session-link
# ---------------------------------------------------------------------------


class SessionLinkBody(BaseModel):
    """A hook reporting that it saw an MCP tool call, so the two session ids can be paired."""

    client_session_id: str
    tool_name: str


@router.post("/session-link")
async def link_client_session(request: Request, body: SessionLinkBody) -> dict:
    """Pair a client (hook) session with its MCP transport session.

    Thin proxy to telemetry-service LinkClientSession. `linked: false` with a reason is a normal
    outcome, not an error: when two agents call the same tool in the same window the server
    refuses rather than risk attributing one agent's work to another.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.telemetry.link_client_session(
            LinkClientSessionRequest(
                client_session_id=body.client_session_id,
                tool_name=body.tool_name,
                # Full precision, not `int(time.time())`: this value is compared
                # against a window measured in seconds, so flooring it throws away
                # up to a second of the very quantity being judged (AF-93).
                observed_at=now_timestamp(),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("LinkClientSession gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "linked": resp.linked,
        "mcp_session_id": resp.mcp_session_id,
        "reason": resp.reason,
    }
