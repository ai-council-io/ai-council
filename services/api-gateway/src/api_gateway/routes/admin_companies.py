"""Platform company-management REST surface (ADR-041 phase 6.1).

Thin proxy to authz-service's company CRUD RPCs, gated on the platform
super-admin role at the router level. These are platform-level operations —
creating, listing, suspending and soft-deleting tenant companies — so unlike the
role surface (which a Company Manager may use within their own company) they are
restricted to platform admins. A Company Manager administers *within* a company
(roles, members) but does not create or enumerate every company.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from ai_council_proto.ai_council.authz.v1 import (
    CreateCompanyRequest,
    ListCompaniesRequest,
    SoftDeleteCompanyRequest,
    UpdateCompanyRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import require_platform_admin
from api_gateway.grpc_errors import LICENCE_AND_POLICY_STATUSES, grpc_error_to_http_text
from api_gateway.schemas.admin_companies import (
    CompanyAdminListResponse,
    CompanyAdminView,
    CreateCompanyBody,
    UpdateCompanyBody,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/companies",
    tags=["admin-companies"],
    dependencies=[Depends(require_platform_admin)],
)


def _http(exc: GRPCError) -> HTTPException:
    """An authz refusal through the gateway's one table (ADR-122).

    ``FAILED_PRECONDITION`` → 403 and ``RESOURCE_EXHAUSTED`` → 402 are this family's —
    :data:`api_gateway.grpc_errors.LICENCE_AND_POLICY_STATUSES` says why. Every other status
    is the table's; the private table this replaced sent PERMISSION_DENIED to 500.
    """
    return grpc_error_to_http_text(
        exc, fallback="authz error", overrides=LICENCE_AND_POLICY_STATUSES,
    )


async def _call(coro: Any) -> Any:  # noqa: ANN401 — passthrough to a betterproto call
    """Await an authz RPC, mapping transport/breaker faults to 503."""
    try:
        return await coro
    except GRPCError as exc:
        raise _http(exc) from exc
    except RuntimeError as exc:  # breaker open / channel acquisition
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
        ) from exc


def _iso(ts: object) -> str | None:
    """Convert a proto Timestamp (``.seconds``-shaped) to ISO-8601, or None."""
    seconds = getattr(ts, "seconds", 0) if ts is not None else 0
    if not seconds:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def _company_view(c: Any) -> CompanyAdminView:  # noqa: ANN401 — betterproto Company
    return CompanyAdminView(
        id=c.id,
        name=c.name,
        slug=c.slug,
        status=c.status,
        created_by=c.created_by,
        created_at=_iso(getattr(c, "created_at", None)),
        updated_at=_iso(getattr(c, "updated_at", None)),
        disk_root=getattr(c, "disk_root", "") or "",
    )


@router.get("", response_model=CompanyAdminListResponse)
async def list_companies(
    request: Request,
    include_deleted: bool = Query(False),  # noqa: FBT001, FBT003
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
) -> CompanyAdminListResponse:
    grpc_pool = request.app.state.grpc_pool
    resp = await _call(
        grpc_pool.authz.list_companies(
            ListCompaniesRequest(
                offset=offset, limit=limit, include_deleted=include_deleted,
            ),
        ),
    )
    return CompanyAdminListResponse(
        companies=[_company_view(c) for c in resp.companies],
        total=resp.total,
    )


@router.post("", response_model=CompanyAdminView, status_code=status.HTTP_201_CREATED)
async def create_company(request: Request, body: CreateCompanyBody) -> CompanyAdminView:
    grpc_pool = request.app.state.grpc_pool
    created_by = getattr(request.state, "user_id", "") or ""
    resp = await _call(
        grpc_pool.authz.create_company(
            CreateCompanyRequest(
                name=body.name,
                slug=body.slug,
                created_by=created_by,
                disk_root=body.disk_root,
            ),
        ),
    )
    return _company_view(resp.company)


@router.patch("/{company_id}", response_model=CompanyAdminView)
async def update_company(
    request: Request, company_id: str, body: UpdateCompanyBody,
) -> CompanyAdminView:
    grpc_pool = request.app.state.grpc_pool
    actor = getattr(request.state, "user_id", "") or ""
    resp = await _call(
        grpc_pool.authz.update_company(
            UpdateCompanyRequest(
                id=company_id,
                name=body.name,
                slug=body.slug,
                status=body.status,
                # proto3 optional: None leaves disk_root unchanged, "" clears it.
                disk_root=body.disk_root,
                actor_user_id=actor,  # ADR-041 phase 10.1.b: audit actor.
            ),
        ),
    )
    return _company_view(resp.company)


@router.delete("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_company(request: Request, company_id: str) -> None:
    grpc_pool = request.app.state.grpc_pool
    actor = getattr(request.state, "user_id", "") or ""
    await _call(
        grpc_pool.authz.soft_delete_company(
            SoftDeleteCompanyRequest(id=company_id, actor_user_id=actor),
        ),
    )
