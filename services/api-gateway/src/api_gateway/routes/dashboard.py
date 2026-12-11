from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.graph.v1 import (
    ProjectRequest as GraphProjectRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ListJobsRequest,
    ListProjectsRequest,
)
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import list_tenant_scope
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.schemas.dashboard import DashboardOverviewResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


# Job status enum from proto (mirror of ``services/api-gateway/routes/jobs.py``).
# `RUNNING` and `PENDING` count as "active" — those are the in-flight states
# the user wants surfaced on the hero tile.
_ACTIVE_JOB_STATUSES: frozenset[int] = frozenset({1, 2})  # PENDING, RUNNING


@router.get(
    "/overview",
    response_model=DashboardOverviewResponse,
)
async def get_dashboard_overview(request: Request) -> dict[str, Any]:
    """Aggregate counters for the dashboard hero strip.

    Fans out to state-service (project list + jobs per project) and
    graph-service (stats per project), summing into four tiles.

    The fan-out is parallel via ``asyncio.gather`` so wall-clock
    latency is bounded by the slowest project's gRPC round-trip
    rather than the sum across all projects.
    """
    grpc_pool = request.app.state.grpc_pool

    # ADR-041: the hero tiles aggregate projects, so they MUST be tenant-scoped
    # exactly like ``GET /projects`` — they sit above that list on the same
    # screen, and a tile counting rows the list does not show is worse than no
    # tile. Both now derive the lens from ``list_tenant_scope`` so the rule
    # cannot drift apart again.
    scope = list_tenant_scope(request)
    if scope is None:
        return DashboardOverviewResponse(total_projects=0).model_dump()

    try:
        projects_resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.list_projects(
                ListProjectsRequest(
                    pagination=Pagination(page=1, page_size=200),
                    scope=scope,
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
        logger.exception("dashboard.overview: failed to list projects")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    project_ids = [p.id for p in projects_resp.projects]
    total_projects = len(project_ids)

    if total_projects == 0:
        return DashboardOverviewResponse(total_projects=0).model_dump()

    # Two parallel batches: stats + active-jobs-count per project.
    stats_results = await asyncio.gather(
        *(_safe_get_stats(grpc_pool, pid) for pid in project_ids),
        return_exceptions=False,
    )
    jobs_results = await asyncio.gather(
        *(_safe_count_active_jobs(grpc_pool, pid) for pid in project_ids),
        return_exceptions=False,
    )

    total_loc = sum(s.get("total_loc", 0) for s in stats_results)
    major_smells = sum(s.get("major_smells", 0) for s in stats_results)
    active_analyses = sum(jobs_results)

    return DashboardOverviewResponse(
        total_projects=total_projects,
        total_loc=total_loc,
        active_analyses=active_analyses,
        major_smells=major_smells,
    ).model_dump()


async def _safe_get_stats(grpc_pool: Any, project_id: str) -> dict[str, Any]:  # noqa: ANN401
    """Fetch graph stats for one project; on failure return zeros.

    A single misanalysed project (e.g. graph never built, Neo4j
    transient error) must not 500 the whole dashboard — log and skip.
    """
    try:
        resp = await grpc_pool.graph.get_stats(
            GraphProjectRequest(project_id=project_id),
        )
        return json.loads(resp.json_payload)
    except Exception as exc:
        logger.warning(
            "dashboard.overview: get_stats failed for project=%s: %s",
            project_id,
            exc,
        )
        return {"total_loc": 0, "major_smells": 0}


async def _safe_count_active_jobs(grpc_pool: Any, project_id: str) -> int:  # noqa: ANN401
    """Count PENDING+RUNNING jobs for a project; on failure return 0.

    Page size 50 is generous for in-flight jobs (you'd typically have
    one). If a project ever exceeds it the count is a low-bound, which
    is the correct conservative behaviour for a hero tile.
    """
    try:
        resp = await grpc_pool.state.list_jobs(
            ListJobsRequest(
                project_id=project_id,
                pagination=Pagination(page=1, page_size=50),
            ),
        )
    except Exception as exc:
        logger.warning(
            "dashboard.overview: list_jobs failed for project=%s: %s",
            project_id,
            exc,
        )
        return 0

    return sum(1 for j in resp.jobs if j.status in _ACTIVE_JOB_STATUSES)
