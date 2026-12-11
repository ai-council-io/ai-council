"""Route for technology stack guidance (proxies to rag-service)."""

from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.rag.v1 import GetStackGuidanceRequest
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.stack_guidance import StackGuidanceResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["technologies"])


@router.get(
    "/{project_id}/technologies/guide",
    response_model=StackGuidanceResponse,
)
async def get_stack_guidance(
    request: Request,
    project_id: str,
    focus: str = Query(
        default="",
        description=(
            "Optional focus area — a technology name (e.g. 'suitecrm', "
            "'django') or topic ('conventions', 'testing')."
        ),
    ),
) -> dict[str, Any]:
    """Get expert guidance for working with the project's technology stack.

    Returns framework-specific conventions, best practices, directory
    structure expectations, common patterns, and pitfalls.  For known
    platforms (SuiteCRM, WordPress, etc.) returns a curated expert guide.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.rag.get_stack_guidance(
            GetStackGuidanceRequest(
                project_id=project_id,
                focus=focus,
            )
        )

        return {
            "guidance": resp.guidance,
            "guide_tech_name": resp.guide_tech_name,
            "source": resp.source,
        }
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to get stack guidance for project %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
