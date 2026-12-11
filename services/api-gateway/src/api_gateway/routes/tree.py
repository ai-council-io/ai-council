from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import ProjectEntityRequest, TreeRequest
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.tree import EntityDetailResponse, TreeLevelResponse, TreePathResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["tree"])


@router.get(
    "/{project_id}/tree",
    response_model=TreeLevelResponse,
)
async def get_project_tree(
    request: Request,
    project_id: str,
    parent: str = Query("", description="FQN of the node whose children to read; empty reads the roots"),
    offset: int = Query(0, description="Where the page starts within the level"),
    limit: int = Query(0, description="Page size; 0 takes graph-service's default"),
) -> dict[str, Any]:
    """One page of one level of the Code tree (ADR-161) — the whole tree is never sent.

    The bounds and the order are graph-service's: a page outside them is refused there (400), and a
    parent its tree does not hold is 404.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_tree(
            TreeRequest(project_id=project_id, parent_fqn=parent, offset=offset, limit=limit),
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
        logger.exception("GetTree call to graph-service failed for %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get(
    "/{project_id}/tree/path",
    response_model=TreePathResponse,
)
async def get_project_tree_path(
    request: Request,
    project_id: str,
    fqn: str = Query(..., description="FQN of the entity to reveal in the Code tree"),
) -> dict[str, Any]:
    """The levels a reader opens to see ``fqn`` in the Code tree, and where it stands in each."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_tree_path(
            ProjectEntityRequest(project_id=project_id, fqn=fqn),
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
        logger.exception("GetTreePath call to graph-service failed for %s", fqn)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get(
    "/{project_id}/entities/{fqn:path}",
    response_model=EntityDetailResponse,
)
async def get_entity_detail(
    request: Request,
    project_id: str,
    fqn: str,
) -> dict[str, Any]:
    """Get detailed information about a single entity."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_entity_detail(
            ProjectEntityRequest(project_id=project_id, fqn=fqn)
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
        logger.exception("Failed to fetch entity detail for %s", fqn)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
