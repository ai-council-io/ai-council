from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from ai_council_proto.ai_council.graph.v1 import (
    FindingsRequest,
    ProblemKindsRequest,
    ProblemsByKindRequest,
    ProjectRequest,
    RiskiestProblemsRequest,
    SmellsForPathsRequest,
)
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.quality import ProblemsByKindQuery, SmellsResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["quality"])


@router.get(
    "/{project_id}/smells",
    response_model=SmellsResponse,
)
async def get_project_smells(
    request: Request,
    project_id: str,
    paths: str = Query(
        "",
        description=(
            "Comma-separated file paths: answer with the problems standing in THESE files, "
            "plus the project's own totals. The paths may be spelled any way the caller has "
            "them — graph-service resolves them to the project's own spellings."
        ),
    ),
    limit: int = Query(
        0, ge=0,
        description="At most this many problems, worst first. 0 = every one of them.",
    ),
) -> dict[str, Any]:
    """Get architectural smells for a project, or the ones standing in named files.

    One road to graph-service whatever was asked (`GetSmellsForPaths` takes an empty path list and
    a zero limit as "everything"), so the gateway forwards the question rather than choosing
    between two answers to it.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_smells_for_paths(
            SmellsForPathsRequest(
                project_id=project_id,
                file_paths=[path for path in (p.strip() for p in paths.split(",")) if path],
                limit=limit,
            ),
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch smells for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/findings")
async def get_project_findings(
    request: Request,
    project_id: str,
    branch: str = Query(
        "",
        description=(
            "The reader's line of development. Empty = the base. A named branch "
            "widens the list to the base PLUS that branch's overlay — where review "
            "findings live — and every row says which of the two it came from in "
            "`origin`."
        ),
    ),
    repo: str = Query("", description="Repository id, when the project has several"),
) -> dict[str, Any]:
    """Findings by source (source-first, ADR-040), on the line the reader names (ADR-162)."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_findings(
            FindingsRequest(project_id=project_id, branch=branch, repo_id=repo)
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch findings for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/analysis-sources")
async def get_project_analysis_sources(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Get the external analysis sources registered for a project."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_analysis_sources(
            ProjectRequest(project_id=project_id)
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch analysis sources for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/measures")
async def get_project_measures(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Get project-level external measures (source-first, ADR-040), by source."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_measures(
            ProjectRequest(project_id=project_id)
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch measures for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/problem-kinds")
async def get_project_problem_kinds(
    request: Request,
    project_id: str,
    branch: str = Query(
        "",
        description=(
            "The reader's line of development. Empty = the base. A named branch "
            "widens the answer to the base PLUS that branch's overlay, and every row "
            "says which of the two it came from in `origin`: the overlay is partial by "
            "construction, so a `base` row means the branch was not asked about it, "
            "never that it is still true there."
        ),
    ),
    repo: str = Query("", description="Repository id, when the project has several"),
) -> dict[str, Any]:
    """Unified list of problem kinds (native + external, source-first ADR-040)."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_problem_kinds(
            ProblemKindsRequest(project_id=project_id, branch=branch, repo_id=repo)
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch problem kinds for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/problems-by-kind")
async def get_project_problems_by_kind(
    request: Request,
    project_id: str,
    query: Annotated[ProblemsByKindQuery, Query()],
) -> dict[str, Any]:
    """One page of the problems of one kind (native or external), unified shape, with the kind's total."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_problems_by_kind(
            ProblemsByKindRequest(
                project_id=project_id, kind=query.kind, branch=query.branch,
                repo_id=query.repo, offset=query.offset, limit=query.limit,
            )
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch problems by kind for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/riskiest-problems")
async def get_project_riskiest_problems(
    request: Request,
    project_id: str,
    limit: int = Query(15, ge=1, le=100, description="Max problems to return"),
    branch: str = Query(
        "",
        description=(
            "The reader's line of development. Empty = the base. A named branch "
            "widens the answer to the base PLUS that branch's overlay, and every row "
            "says which of the two it came from in `origin`: the overlay is partial by "
            "construction, so a `base` row means the branch was not asked about it, "
            "never that it is still true there."
        ),
    ),
    repo: str = Query("", description="Repository id, when the project has several"),
) -> dict[str, Any]:
    """Problems ranked by refactor-danger (severity x blast-radius, source-first)."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_riskiest_problems(
            RiskiestProblemsRequest(
                project_id=project_id, limit=limit, branch=branch, repo_id=repo,
            )
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch riskiest problems for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
