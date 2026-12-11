"""Admin REST surface for runtime-editable Council config (T1.11.c.i).

Three endpoints under ``/api/v1/admin/system-config`` (admin-gated):

* ``GET /``                  — list metadata (no values)
* ``PUT /{key}``             — upsert a value
* ``DELETE /{key}``          — clear a key

Values never appear in responses — write-only fields on the admin UI.
The plaintext crosses the wire on PUT only (HTTPS in production); audit
metadata flows back so the UI can render "configured by X at T".

Why no GET-with-value endpoint: forge-service reads creds via internal
gRPC (`StateService.GetSystemConfig`) directly, not through api-gateway.
The admin UI is write-only; if an operator needs to inspect a stored
secret they should rotate it via PUT rather than read it back.

The state-service allowlist
(:data:`state_service.system_config_rpcs.SUPPORTED_SYSTEM_CONFIG_KEYS`) is the
source of truth for which keys are accepted — gateway forwards the key
verbatim and surfaces the gRPC ``INVALID_ARGUMENT`` as HTTP 400.
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    DeleteSystemConfigRequest,
    ListSystemConfigKeysRequest,
    SetSystemConfigRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from grpclib import GRPCError

from api_gateway.dependencies import require_admin
from api_gateway.grpc_errors import PRECONDITION_IS_412, grpc_error_to_http_text
from api_gateway.schemas.system_config import (
    ListSystemConfigResponse,
    SystemConfigEntryResponse,
)
from api_gateway.schemas.system_config import (
    SetSystemConfigRequest as RestSetRequest,
)
from api_gateway.timestamps import timestamp_to_iso

logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/v1/admin/system-config",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


def _entry_to_response(e: object) -> SystemConfigEntryResponse:
    return SystemConfigEntryResponse(
        key=getattr(e, "key", ""),
        updated_at=timestamp_to_iso(getattr(e, "updated_at", None)),
        updated_by=getattr(e, "updated_by", "") or None,
        # Empty proto string means "state-service classified this key as a
        # secret (or did not classify it at all)" — surface that as None so
        # the UI can tell "no value to show" from "value is an empty string".
        value=getattr(e, "value", "") or None,
    )


def _map_grpc_to_http(exc: GRPCError) -> HTTPException:
    """The gateway's one table, with this route family's one exception (ADR-122).

    ``FAILED_PRECONDITION`` → 412: the installation must be configured first (encryption
    keys missing, a provider not set up, an address the outbound guard refuses), which the
    settings page reads as exactly that — :data:`api_gateway.grpc_errors.PRECONDITION_IS_412`.
    Every other status is the table's, with the server's sentence. This used to be a
    private table that sent the statuses it did not name — NOT_FOUND, ALREADY_EXISTS,
    PERMISSION_DENIED — to 500.
    """
    return grpc_error_to_http_text(exc, overrides=PRECONDITION_IS_412)


@router.get("", response_model=ListSystemConfigResponse)
async def list_system_config(request: Request) -> ListSystemConfigResponse:
    """List metadata for every persisted system_config row."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_system_config_keys(
            ListSystemConfigKeysRequest(),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    entries = [_entry_to_response(e) for e in resp.entries]
    return ListSystemConfigResponse(entries=entries)


@router.put("/{key}", response_model=SystemConfigEntryResponse)
async def set_system_config(
    request: Request,
    body: RestSetRequest,
    key: str = Path(..., min_length=1, max_length=128),
) -> SystemConfigEntryResponse:
    """Upsert a system_config value.

    ``actor_id`` is stamped from the authenticated session
    (``request.state.user_id``) — the body never carries it so a curl-
    driven request can't forge a different audit author.
    """
    actor_id = getattr(request.state, "user_id", "") or ""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.set_system_config(
            SetSystemConfigRequest(
                key=key,
                value=body.value,
                actor_id=actor_id,
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    return _entry_to_response(resp.entry)


@router.delete("/{key}")
async def delete_system_config(
    request: Request,
    key: str = Path(..., min_length=1, max_length=128),
) -> dict[str, bool]:
    """Clear a system_config row. ``deleted=False`` if no row matched.

    The endpoint is idempotent — repeated calls return ``deleted=False``
    after the first successful delete, never an error.
    """
    actor_id = getattr(request.state, "user_id", "") or ""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.delete_system_config(
            DeleteSystemConfigRequest(key=key, actor_id=actor_id),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    return {"deleted": bool(resp.deleted)}
