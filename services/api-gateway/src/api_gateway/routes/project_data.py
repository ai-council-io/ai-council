"""System Health: project data left behind, the archives of deleted projects (ADR-180), and the
vector index held against the graph (ADR-191).

Thin: the reports are state-service's (written by the orchestrator's sweeps), a purge is the
orchestrator's (which re-checks every condition at the moment of the click), an archive is
state-service's. Platform admin only — this is install-wide housekeeping, like the rest of
System Health.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import UTC, datetime
from typing import Any

from ai_council_proto.ai_council.common.v1 import TenantScope
from ai_council_proto.ai_council.graph.v1 import (
    GetKnowledgeReviewHealthRequest,
    KnowledgeReviewProjectHealth,
)
from ai_council_proto.ai_council.orchestrator.v1 import PurgeOrphanScopeRequest
from ai_council_proto.ai_council.state.v1 import (
    GetOrphanSweepRequest,
    GetProjectArchiveRequest,
    GetVectorReconcileRequest,
    ListProjectArchivesRequest,
    ProjectArchiveInfo,
    VectorReconcilePass,
)
from ai_council_proto.ai_council.vector.v1 import CollectionGeneration, ListGenerationsRequest
from ai_council_shared.tenant_scope import scope_every_company
from ai_council_shared.work_budget import KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT, budget_in_force
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from grpclib import GRPCError

from api_gateway.content_disposition import content_disposition
from api_gateway.dependencies import may_list_across_companies, require_platform_admin
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.routes.export import knowledge_bundle_filename
from api_gateway.routes.projects import _every_project
from api_gateway.schemas.project_data import (
    KnowledgeReviewHealthReport,
    OrphanDataReport,
    OrphanPurgeAccepted,
    ProjectArchiveList,
    VectorIndexReport,
)
from api_gateway.wire_time import unix_moment

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_platform_admin)],
)


@router.get("/orphan-data", response_model=OrphanDataReport)
async def orphan_data(request: Request) -> dict[str, Any]:
    """The orphan sweep's last look: every graph scope whose project is gone, with its verdict."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.get_orphan_sweep(GetOrphanSweepRequest()),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    if not resp.swept:
        return {"swept": False}
    return {
        "swept": True,
        "swept_at": unix_moment(resp.swept_at),
        "interval_seconds": resp.interval_seconds,
        "failure": resp.failure or None,
        "scopes_seen": resp.scopes_seen,
        "live_projects": resp.live_projects,
        "orphans": [
            {
                "project_id": o.project_id,
                "nodes": o.nodes,
                "overlay_nodes": o.overlay_nodes,
                "analysis_nodes": o.analysis_nodes,
                "authored_nodes": o.authored_nodes,
                "last_write": o.last_write or None,
                "nodes_by_kind": dict(o.nodes_by_kind),
                "verdict": o.verdict,
                "reason": o.reason,
            }
            for o in resp.orphans
        ],
    }


@router.get("/knowledge-review", response_model=KnowledgeReviewHealthReport)
async def knowledge_review_health(request: Request) -> dict[str, Any]:
    """How every project's knowledge review is doing (KC-2.9, R-KR-34…36) — graph-service decides
    each state and its reason; this passes them on field for field."""
    if not may_list_across_companies(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Platform admin access required",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        query = GetKnowledgeReviewHealthRequest(include_diagnostics=True)
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.graph.get_knowledge_review_health(query),
        )
    except GRPCError as exc:
        logger.warning("Reading the knowledge review health failed", exc_info=True)
        raise grpc_error_to_http_text(exc) from exc
    projects = [
        {f.name: getattr(p, f.name) for f in dataclasses.fields(KnowledgeReviewProjectHealth)}
        for p in resp.projects
    ]
    await _attach_queue_controls(grpc_pool, projects, scope_every_company())
    return {
        # Field for field; the nested measurement is a dataclass, which FastAPI reads as its fields.
        "projects": projects,
        "window_seconds": resp.window_seconds,
        "as_of": resp.as_of,
        "precision_confidence": resp.precision_confidence,
        "code_holds_to_draw": resp.code_holds_to_draw,
        "entry_max_chars": resp.entry_max_chars,
    }


def _queue_controls(settings_json: str) -> dict[str, Any]:
    try:
        settings = json.loads(settings_json or "{}").get("knowledge_review") or {}
        enabled = settings.get("enabled", True)
        if not isinstance(enabled, bool):
            return {"unknown_reason": "the stored review switch is invalid"}
        budget = budget_in_force(settings, "daily_budget", KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT)
    except (ValueError, AttributeError):
        logger.warning("Stored knowledge review controls could not be read", exc_info=True)
        return {"unknown_reason": "the stored knowledge review settings could not be read"}
    return {"enabled": enabled, "daily_budget": budget.budget}


async def _attach_queue_controls(
    grpc_pool: GRPCClientPool, projects: list[dict[str, Any]], scope: TenantScope,
) -> None:
    diagnosed = [p for p in projects if p["diagnostics"] is not None]
    if not diagnosed:
        return
    try:
        settings = {
            p.id: p.settings_json for p in await _every_project(grpc_pool, scope, include_deleting=True)
        }
        missing = "the project is absent from state-service"
    except Exception:  # noqa: BLE001 — graph diagnostics still answer
        logger.warning("Could not read review controls from state-service", exc_info=True)
        settings = {}
        missing = "state-service could not provide the project settings"
    for row in diagnosed:
        stored = settings.get(row["project_id"])
        row["queue_controls"] = _queue_controls(stored) if stored is not None else {"unknown_reason": missing}


@router.get("/vector-index", response_model=VectorIndexReport)
async def vector_index(request: Request) -> dict[str, Any]:
    """The vector index reconcile's latest pass and its latest removal (ADR-191), and what serves
    each collection with the move to another model in progress (ADR-199).

    The two come from two services and fail separately: an unreachable vector-service leaves the
    reconcile report whole and says so in `generations_error`, never as an empty list of collections.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.get_vector_reconcile(GetVectorReconcileRequest()),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    generations: dict[str, Any]
    try:
        listed = await retry_idempotent_grpc(
            lambda: grpc_pool.vector.list_generations(ListGenerationsRequest()),
        )
        generations = {"generations": [_generation(c) for c in listed.collections]}
    except Exception as exc:  # noqa: BLE001 — the half that failed is named; the other half stands
        logger.warning("Reading the vector generations from vector-service failed", exc_info=True)
        generations = {"generations": None, "generations_error": f"vector-service could not be asked: {exc}"}
    if not resp.reconciled:
        return {"reconciled": False, **generations}
    return {
        "reconciled": True,
        "latest": _reconcile_pass(resp.latest),
        # A recorded pass always has its start (state-service refuses one without): a zero start
        # is the message's default, the answer "no pass ever removed anything".
        "last_removal": _reconcile_pass(resp.last_removal) if resp.last_removal.started_at else None,
        **generations,
    }


def _generation(one: CollectionGeneration) -> dict[str, Any]:
    move = one.building
    return {
        "collection": one.collection,
        "physical": one.physical,
        "model": one.model,
        "registered_model": one.registered_model,
        "points": one.points if one.points >= 0 else None,
        "previous_physical": one.previous_physical or None,
        "previous_model": one.previous_model or None,
        # betterproto materialises an unset message field as its default: an empty physical name
        # is "no move", since a move always names the generation it builds.
        "building": None if not move.physical else {
            "physical": move.physical,
            "model": move.model,
            "stage": move.stage,
            "copied": move.copied,
            "failed": move.failed,
            "failures": [{"point_id": f.point_id, "reason": f.reason} for f in move.failures],
            "last_error": move.last_error or None,
            "started_at": move.started_at or None,
            "updated_at": move.updated_at or None,
        },
    }


def _reconcile_pass(one: VectorReconcilePass) -> dict[str, Any]:
    return {
        "started_at": unix_moment(one.started_at),
        "finished_at": unix_moment(one.finished_at),
        "interval_seconds": one.interval_seconds,
        "failure": one.failure or None,
        "collections": [
            {
                "name": c.name,
                "scanned": c.scanned,
                "removed_absent": c.removed_absent,
                "removed_retired": c.removed_retired,
                "kept": c.kept,
                "without_fqn": c.without_fqn,
                "unreadable_pages": c.unreadable_pages,
                "not_removed": c.not_removed,
                "removed_examples": list(c.removed_examples),
            }
            for c in one.collections
        ],
    }


@router.post(
    "/orphan-data/{project_id}/purge",
    response_model=OrphanPurgeAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def purge_orphan_data(request: Request, project_id: str) -> dict[str, Any]:
    """Purge one orphan scope. The orchestrator re-checks everything the report judged — the
    project is gone, nothing authored, quiet for the window — and refuses with the reason (409)
    when any of it no longer holds."""
    grpc_pool = request.app.state.grpc_pool
    user_id = getattr(request.state, "user_id", "") or ""
    try:
        resp = await grpc_pool.orchestrator.purge_orphan_scope(
            PurgeOrphanScopeRequest(project_id=project_id, confirmed_by=user_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    logger.warning(
        "Orphan data purge requested: project_id=%s by_user=%s workflow=%s started=%s",
        project_id, user_id or "-", resp.workflow_id, resp.started,
    )
    return {"workflow_id": resp.workflow_id, "started": resp.started}


def _archive_view(a: ProjectArchiveInfo) -> dict[str, Any]:
    return {
        "id": a.id,
        "project_id": a.project_id,
        "project_name": a.project_name,
        "company_id": a.company_id or None,
        "archived_by": a.archived_by or None,
        "reason": a.reason,
        "archived_at": unix_moment(a.archived_at),
        "knowledge_entries": a.knowledge_entries,
        "conventions": a.conventions,
        "bundle_bytes": a.bundle_bytes,
    }


@router.get("/project-archives", response_model=ProjectArchiveList)
async def project_archives(request: Request) -> dict[str, Any]:
    """Every deleted project's archive, newest first.

    Every company's, said out loud (ADR-065): this is a platform admin's install-wide surface,
    and a deleted project is no longer in any company's listing to scope it by.
    """
    # The router admits only the platform admin already; the authority is restated where the
    # wide lens is minted, so moving this route to another router cannot open it to anyone else.
    if not may_list_across_companies(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Platform admin access required",
        )
    scope = scope_every_company()
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.list_project_archives(ListProjectArchivesRequest(scope=scope)),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return {"archives": [_archive_view(a) for a in resp.archives]}


@router.get("/project-archives/{archive_id}/download")
async def download_project_archive(request: Request, archive_id: str) -> Response:
    """The archive's bundle — the export format (ADR-023), importable into any project."""
    grpc_pool = request.app.state.grpc_pool
    try:
        archive = await grpc_pool.state.get_project_archive(
            GetProjectArchiveRequest(archive_id=archive_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    info = archive.info
    filename = knowledge_bundle_filename(
        info.project_name, info.project_id,
        dated=datetime.fromtimestamp(info.archived_at, UTC) if info.archived_at else None,
    )
    return Response(
        content=bytes(archive.bundle),
        media_type="application/json",
        headers={"Content-Disposition": content_disposition(filename)},
    )
