"""Admin connection-test endpoint for forge providers (T1.11.c.iii).

``POST /api/v1/admin/forge-providers/{provider}/test`` runs a dry-run
credential validation against the configured provider via forge-service
``TestProviderConnection`` and returns ``{ok, error_message}`` so the
``/admin/forge-providers`` UI can show an inline result next to the Save
button.

Admin-gated (sibling of the system-config admin surface, T1.11.c.i), but
the response carries no secrets — only a boolean and a short message.
The forge RPC returns an inline result for every credential-level
outcome (not configured / unreachable / rejected); only genuine
infrastructure faults (forge-service or state-service down) surface here
as 5xx.
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.forge.v1 import (
    ListAppInstallationsRequest,
    TestProviderConnectionRequest,
)
from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.dependencies import require_admin
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.forge_admin import AppInstallationList

logger = logging.getLogger(__name__)

# The shared forge list (ADR-213), so an unknown provider fails fast with a crisp
# 400 before a gRPC round-trip.
_KNOWN_PROVIDERS = FORGE_PROVIDER_KEYS


router = APIRouter(
    prefix="/api/v1/admin/forge-providers",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


@router.post("/{provider}/test")
async def test_provider_connection(
    request: Request,
    provider: str = Path(..., min_length=1, max_length=32),
) -> dict[str, object]:
    """Dry-run validate the configured credentials for ``provider``.

    Returns ``{ok, error_message}`` (HTTP 200) for every credential-level
    outcome so the UI renders it inline.  Genuine infrastructure faults
    map to 503 (transient) or 500.
    """
    if provider not in _KNOWN_PROVIDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown provider {provider!r}; expected one of {sorted(_KNOWN_PROVIDERS)}.",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.forge.test_provider_connection(
            # Under per-user creds forge-service resolves the caller's own
            # credentials, so it needs a user_id. This route is behind
            # ``require_admin``, so ``request.state.user_id`` is always set.
            # For gitlab this dry-runs the admin's OWN per-user OAuth app (the
            # (client_id, client_secret) pair they registered) plus the
            # deployment base_url reachability; github is deployment-level (a
            # single GitHub App) and ignores user_id.
            TestProviderConnectionRequest(
                provider=provider,
                user_id=request.state.user_id,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc.message),
            ) from exc
        if exc.status == GRPCStatus.UNAVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Forge service unavailable. Try again.",
            ) from exc
        logger.exception("TestProviderConnection failed for provider=%s", provider)
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        # Healing-stub pool: breaker open / channel acquisition failure —
        # a transient infrastructure fault, not a 500.
        logger.warning("TestProviderConnection transport error for %s: %s", provider, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Forge service unavailable. Try again.",
        ) from exc

    return {"ok": bool(resp.ok), "error_message": resp.error_message or ""}


@router.get("/{provider}/installations", response_model=AppInstallationList)
async def list_app_installations(
    request: Request,
    provider: str = Path(..., min_length=1, max_length=32),
) -> dict[str, object]:
    """The GitHub App's installations as GitHub lists them, marked recorded or not (ADR-172).

    An App installed while its Setup URL was missing is on GitHub and not in Council; this is
    where an admin sees it. Thin: forge-service reads GitHub as the App and joins state-service's
    record; its refusals keep their sentence (409 not configured or refused, 503 not answering).
    """
    if provider not in _KNOWN_PROVIDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown provider {provider!r}; expected one of {sorted(_KNOWN_PROVIDERS)}.",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.forge.list_app_installations(
            ListAppInstallationsRequest(provider=provider),
        )
    except GRPCError as exc:
        logger.warning(
            "ListAppInstallations failed for provider=%s: %s", provider, exc.status, exc_info=True,
        )
        raise grpc_error_to_http_text(exc) from exc
    return {
        "installations": [
            {
                "installation_id": i.installation_id,
                "account_login": i.account_login,
                "account_type": i.account_type,
                "repository_selection": i.repository_selection,
                "html_url": i.html_url,
                "installed_at": (
                    i.installed_at.seconds
                    if i.installed_at is not None and i.installed_at.seconds else None
                ),
                "recorded": bool(i.recorded),
                "recorded_for_user_id": i.recorded_for_user_id or None,
                "recorded_for_email": i.recorded_for_email or None,
                "suspended": bool(i.suspended),
            }
            for i in resp.installations
        ],
        "complete": bool(resp.complete),
    }
