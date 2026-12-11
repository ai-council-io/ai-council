"""Routes for code search — thin proxy onto parser-service.

The walker itself lives in parser-service (see
``services/parser-service/src/parser_service/code_search.py``). The
gateway only resolves the project_id to a path and forwards to the
domain service. Putting the walker here used to freeze the gateway
event loop (incident: 2026-04-30) and violated the no-god-service /
thin-gateway conventions.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import ResolveLocationRequest
from ai_council_proto.ai_council.parser.v1 import CodeSearchRequest
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest as ProtoGetProject,
)
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.code_search import (
    CodeSearchFileCap,
    CodeSearchMatch,
    CodeSearchResponse,
    ResolveLocationResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["code-search"])


@router.get(
    "/{project_id}/code-search",
    response_model=CodeSearchResponse,
)
async def code_search(
    request: Request,
    project_id: str,
    q: str = Query(..., min_length=1, max_length=200, description="Text to search for"),
    glob: str = Query("*.py", description="File glob pattern"),
    limit: int = Query(50, ge=1, le=200, description="Maximum matches"),
    context_lines: int = Query(2, ge=0, le=5, description="Context lines around match"),
    regex: bool = Query(False, description="Treat q as a Python regex"),
    case: str = Query(
        "smart",
        pattern="^(smart|sensitive|insensitive)$",
        description="Case mode: smart (uppercase in q -> sensitive), sensitive, insensitive",
    ),
    max_matches_per_file: int = Query(
        10, ge=0, le=200, description="Cap matches per file; 0 = no cap",
    ),
) -> dict[str, Any]:
    """Resolve project_id → path and forward the search to parser-service."""
    grpc_pool = request.app.state.grpc_pool

    try:
        proj_resp = await grpc_pool.state.get_project(ProtoGetProject(id=project_id))
        repo_path = proj_resp.project.path
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        ) from exc

    try:
        search_resp = await grpc_pool.parser.code_search(CodeSearchRequest(
            project_path=repo_path,
            pattern=q,
            glob=glob,
            limit=limit,
            context_lines=context_lines,
            regex=regex,
            case_mode=case,
            max_matches_per_file=max_matches_per_file,
        ))
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("parser-service code_search failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return CodeSearchResponse(
        matches=[
            CodeSearchMatch(
                file_path=m.file_path,
                line_number=m.line_number,
                line_content=m.line_content,
                context=list(m.context),
            )
            for m in search_resp.matches
        ],
        total=len(search_resp.matches),
        query=q,
        truncated=search_resp.truncated,
        truncation_reason=search_resp.truncation_reason,
        capped_files=[
            CodeSearchFileCap(
                file_path=c.file_path,
                total_matches=c.total_matches,
                shown_matches=c.shown_matches,
            )
            for c in search_resp.capped_files
        ],
    ).model_dump()


@router.get(
    "/{project_id}/resolve-location",
    response_model=ResolveLocationResponse,
)
async def resolve_location(
    request: Request,
    project_id: str,
    file_path: str = Query(..., description="Relative file path within project"),
    line: int = Query(1, ge=1, description="Line number to resolve"),
) -> dict[str, Any]:
    """Resolve a file path + line number to the nearest entity FQN.

    Finds the entity whose definition starts at or before the given line.
    Used by code search to navigate from grep results to entity detail.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.resolve_location(
            ResolveLocationRequest(
                project_id=project_id,
                file_path=file_path,
                line=line,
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
        logger.exception("Failed to resolve location")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
