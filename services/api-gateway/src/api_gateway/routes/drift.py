"""Routes for code-level drift detection."""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import ProjectRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.drift import DriftResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["drift"])


@router.get(
    "/{project_id}/drift",
    response_model=DriftResponse,
)
async def get_drift(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Get drift detection: violations, allowed dependencies, and stats."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_drift(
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
        logger.exception("Failed to fetch drift for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
