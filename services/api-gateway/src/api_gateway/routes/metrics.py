"""Routes for metrics dashboard -- quality scores, fitness functions."""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import ProjectRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.metrics import FitnessFunctionItem, MetricsDashboardResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["metrics"])


@router.get(
    "/{project_id}/quality-scores",
    response_model=MetricsDashboardResponse,
)
async def get_quality_scores(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Get ISO 25010 quality scores + fitness functions + conventions."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_quality_scores(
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
        logger.exception("Failed to fetch metrics for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get(
    "/{project_id}/fitness",
    response_model=list[FitnessFunctionItem],
)
async def get_fitness_functions(
    request: Request,
    project_id: str,
) -> object:
    """Get fitness function evaluations."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_fitness_functions(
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
        logger.exception("Failed to fetch fitness functions for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
