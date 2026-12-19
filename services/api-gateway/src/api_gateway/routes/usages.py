"""Routes for find_usages -- who imports/calls/inherits a given entity."""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import FindPathRequest, FindUsagesRequest
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.usages import UsagesResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["usages"])


@router.get(
    "/{project_id}/usages/{fqn:path}",
    response_model=UsagesResponse,
)
async def find_usages(
    request: Request,
    project_id: str,
    fqn: str,
    limit: int = Query(50, ge=1, le=200, description="Maximum results"),
    exclude_tests: bool = Query(False, description="Exclude usages from test code"),
) -> dict[str, Any]:
    """Find all usages (reverse references) of a code entity."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.find_usages(
            FindUsagesRequest(
                project_id=project_id,
                fqn=fqn,
                limit=limit, exclude_tests=exclude_tests,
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
        logger.exception("Failed to find usages for %s", fqn)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/path")
async def find_path(
    request: Request,
    project_id: str,
    from_fqn: str = Query(..., alias="from", description="Source entity FQN"),
    to_fqn: str = Query(..., alias="to", description="Target entity FQN"),
    max_depth: int = Query(8, ge=1, le=15, description="Max path length"),
    rels: str | None = Query(None, description="Comma-separated relationship types"),
) -> dict[str, Any]:
    """Find the shortest relationship path between two entities."""
    grpc_pool = request.app.state.grpc_pool
    rel_list = [r.strip() for r in rels.split(",") if r.strip()] if rels else []
    try:
        resp = await grpc_pool.graph.find_path(
            FindPathRequest(
                project_id=project_id,
                from_fqn=from_fqn,
                to_fqn=to_fqn,
                max_depth=max_depth,
                rels=rel_list,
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
        logger.exception("Failed to find path %s -> %s", from_fqn, to_fqn)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
