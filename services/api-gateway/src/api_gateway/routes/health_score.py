"""Route for aggregated project health score.

Thin proxy to graph-service GetHealthScore RPC.
All computation happens in graph-service domain layer.
"""

from __future__ import annotations

import json
import logging

from ai_council_proto.ai_council.graph.v1 import ProjectRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.health_score import HealthScoreResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["health-score"])


@router.get(
    "/{project_id}/health-score",
    response_model=HealthScoreResponse,
)
async def get_health_score(
    request: Request,
    project_id: str,
) -> dict:
    """Get aggregated project health score (0-10).

    Proxies to graph-service which combines ISO 25010 quality scores,
    smell density, fitness functions, and cyclic dependency data.
    """
    grpc_pool = request.app.state.grpc_pool

    try:
        resp = await grpc_pool.graph.get_health_score(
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
        logger.exception("Failed to fetch health score for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
