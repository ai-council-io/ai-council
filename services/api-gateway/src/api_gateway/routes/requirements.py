"""Requirement coverage — which requirements no test covers, and where the tracing breaks
(KC-2.13, R-KR-45).

A thin proxy over graph-service's `GetRequirementCoverage`: the report, its breaks included, is
decided there and forwarded whole.
"""
from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import GetRequirementCoverageRequest
from fastapi import APIRouter, Depends, Request
from grpclib import GRPCError

from api_gateway.dependencies import require_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.schemas.requirements import RequirementCoverageReport

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["requirements"])

_view = Depends(require_project_permission("knowledge", "view"))


@router.get(
    "/{project_id}/requirements/coverage", response_model=RequirementCoverageReport, dependencies=[_view],
)
async def get_requirement_coverage(project_id: str, request: Request) -> dict[str, Any]:
    """The project's requirements, the tests and items naming each, and every break."""
    pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(lambda: pool.graph.get_requirement_coverage(
            GetRequirementCoverageRequest(project_id=project_id),
        ))
    except GRPCError as exc:
        logger.warning("Reading the requirement coverage of project %s failed", project_id, exc_info=True)
        raise grpc_error_to_http(exc) from exc
    return {
        "requirements": [
            {
                "id": r.id, "fqn": r.fqn, "title": r.title, "status": r.status,
                "tests": [{"path": t.path, "test": t.test, "line": t.line} for t in r.tests],
                "items": [{"fqn": i.fqn, "title": i.title, "status": i.status} for i in r.items],
            }
            for r in resp.requirements
        ],
        "unknown_references": [
            {"id": u.id, "path": u.path, "test": u.test, "line": u.line} for u in resp.unknown_references
        ],
        "duplicates": [
            {"id": d.id, "entries": [{"fqn": e.fqn, "title": e.title, "status": e.status} for e in d.entries]}
            for d in resp.duplicates
        ],
        "untested": list(resp.untested),
        "unnamed": list(resp.unnamed),
        "no_open_item": list(resp.no_open_item),
        "items_without_status": [
            {"fqn": i.fqn, "title": i.title, "status": i.status} for i in resp.items_without_status
        ],
        "tested_but_not_implemented": list(resp.tested_but_not_implemented),
        "unreadable_files": list(resp.unreadable_files),
        "untested_unknown": resp.untested_unknown,
        "reason": resp.reason,
        "items_read": resp.items_read,
    }
