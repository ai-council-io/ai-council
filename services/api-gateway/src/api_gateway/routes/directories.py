"""Proxy directory listing requests to parser-service (ADR-041 phase 8.2).

Browsing the projects volume is the precursor to creating a project from disk.
Two guards apply:

* the ``project_create:disk`` capability gate (phase 3.3.c) — a caller without
  disk-create rights is denied before any proxy call;
* per-company *root* scoping (phase 8.2) — the listing is confined to the caller's
  company ``disk_root``. A platform admin browses the whole volume; a non-admin
  whose company has no ``disk_root`` configured (NULL) gets nothing (fail-closed).
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from ai_council_proto.ai_council.authz.v1 import GetCompanyRequest
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.config import settings
from api_gateway.dependencies import require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["directories"])

# ADR-041 phase 3.3.c: gate browsing on the ``project_create:disk`` capability so
# callers without disk-create rights cannot enumerate the projects volume.
_require_disk_browse = Depends(
    require_permission("project_create", "disk", "create"),
)


def _parser_http_base() -> str:
    """Derive parser-service HTTP base URL from gRPC host config."""
    # gRPC host is "parser-service:50051", HTTP is on port 8001
    host = settings.parser_service_host.split(":")[0]
    return f"http://{host}:8001"


async def _resolve_company_root(request: Request) -> str | None:
    """Resolve the filesystem root the caller is allowed to browse.

    Returns:
        * ``""`` — browse the whole volume (platform admin).
        * a non-empty prefix — the caller's company ``disk_root``.
        * ``None`` — no disk access (fail-closed): non-admin with no company, an
          unreachable authz-service, or a company whose ``disk_root`` is NULL.
    """
    if (getattr(request.state, "user_role", "") or "") == "admin":
        return ""  # platform admin browses everything, no authz round-trip
    company_id = getattr(request.state, "company_id", "") or ""
    if not company_id:
        return None
    try:
        resp = await request.app.state.grpc_pool.authz.get_company(
            GetCompanyRequest(id=company_id),
        )
    except (GRPCError, RuntimeError):
        # authz down / company missing → fail-closed, never fall back to "browse all".
        logger.warning(
            "authz unavailable resolving disk_root for %s — fail-closed", company_id,
        )
        return None
    return (getattr(resp.company, "disk_root", "") or "") or None


@router.get("/directories", dependencies=[_require_disk_browse])
async def list_directories(
    request: Request,
    subpath: str = Query("", description="Subdirectory to list"),
) -> dict[str, Any]:
    """Proxy directory listing to parser-service, scoped to the company root."""
    root = await _resolve_company_root(request)
    if root is None:
        # No disk access for this caller — return an empty listing, never leak
        # the existence of paths outside the (absent) company root.
        return {"directories": [], "root": subpath}

    base = _parser_http_base()
    params: dict[str, str] = {}
    if subpath:
        params["subpath"] = subpath
    if root:
        params["root"] = root
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{base}/directories", params=params)
            resp.raise_for_status()
            return resp.json()
    except httpx.HTTPError as exc:
        logger.exception("Failed to list directories from parser-service")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Parser service unavailable: {exc}",
        ) from exc
