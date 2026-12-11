"""Routes for architecture layers, violations, and detected patterns."""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ArchitectureAsOfRequest,
    ProjectRequest,
)
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import graph_json_read
from api_gateway.schemas.architecture import (
    ArchitectureResponse,
    ComponentVocabularyResponse,
    DetectedPatternItem,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["architecture"])


@router.get(
    "/{project_id}/architecture",
    response_model=ArchitectureResponse,
)
async def get_architecture(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Get architecture groups, layer violations, and detected patterns."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_architecture(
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
        logger.exception("Failed to fetch architecture for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/architecture/as-of")
async def get_architecture_as_of(
    request: Request,
    project_id: str,
    at: str = "",
    compare_to: str = "",
    kinds: str = "",
    branch: str = "",
    repo_id: str = "",
    task_id: str = "",
) -> dict[str, Any]:
    """How the architecture looked at a moment, and what changed since (AM-9.2, ADR-064).

    `at` empty means now. `compare_to` adds the diff FROM `at` TO that second moment.
    `branch` picks the line of development; empty is the base line.

    A separate path segment rather than a query flag on `/architecture`: that endpoint answers
    from the live graph and this one from the versioned layer, and one URL returning two
    differently-sourced answers is how a caller ends up comparing them without knowing.
    """
    kind_list = [k.strip() for k in kinds.split(",") if k.strip()] if kinds else []
    return await graph_json_read(
        lambda: request.app.state.grpc_pool.graph.get_architecture_as_of(
            ArchitectureAsOfRequest(
                project_id=project_id,
                at=at,
                compare_to=compare_to,
                kinds=kind_list,
                branch=branch,
                repo_id=repo_id,
                task_id=task_id,
            ),
        ),
        what="Architecture history",
    )


@router.get(
    "/{project_id}/patterns",
    response_model=list[DetectedPatternItem],
)
async def get_patterns(
    request: Request,
    project_id: str,
) -> object:
    """Get detected design patterns with participants."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_patterns(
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
        logger.exception("Failed to fetch patterns for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get(
    "/{project_id}/components",
    response_model=ComponentVocabularyResponse,
)
async def get_component_vocabulary(request: Request, project_id: str) -> dict[str, Any]:
    """The names a defect's component tag may use without being called foreign (ADR-234, DF-7.3)."""
    return await graph_json_read(
        lambda: request.app.state.grpc_pool.graph.get_component_vocabulary(ProjectRequest(project_id=project_id)),
        what="Component vocabulary",
    )
