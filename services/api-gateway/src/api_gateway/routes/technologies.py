"""Routes for project technology stack detection results."""

from __future__ import annotations

import contextlib
import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import ProjectRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.technologies import TechnologiesResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["technologies"])

# Mapping from category to StackSummary field name.
_CATEGORY_TO_FIELD: dict[str, str] = {
    "backend_framework": "backend_frameworks",
    "frontend_framework": "frontend_frameworks",
    "platform": "platforms",
    "database": "databases",
    "orm": "orms",
    "testing": "testing",
    "build_tool": "build_tools",
    "ci_cd": "ci_cd",
    "runtime": "runtime",
    "library": "libraries",
}


@router.get(
    "/{project_id}/technologies",
    response_model=TechnologiesResponse,
)
async def get_technologies(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Get detected technology stack for a project."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_technologies(
            ProjectRequest(project_id=project_id)
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch technologies for project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    technologies = []
    summary: dict[str, list[str]] = {v: [] for v in _CATEGORY_TO_FIELD.values()}

    rows = json.loads(resp.json_payload or "{}").get("technologies", [])
    for vals in rows:
        version = vals.get("version", "") or ""
        display = vals.get("display_name", vals.get("name", ""))
        label = f"{display} {version}".strip() if version else display
        category = vals.get("category", "")

        confidence = 0.0
        with contextlib.suppress(TypeError, ValueError):
            confidence = float(vals.get("confidence", "0"))

        technologies.append({
            "name": vals.get("name", ""),
            "display_name": display,
            "category": category,
            "version": version,
            "confidence": confidence,
            "evidence": vals.get("evidence", "{}"),
        })

        field = _CATEGORY_TO_FIELD.get(category)
        if field:
            summary[field].append(label)

    return {"technologies": technologies, "summary": summary}
