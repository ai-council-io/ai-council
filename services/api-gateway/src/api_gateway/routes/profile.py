from __future__ import annotations

import contextlib
import json
import logging

from ai_council_proto.ai_council.state.v1 import (
    ApiKeyInfo,
    CreateApiKeyRequest,
    DeleteRevokedApiKeysRequest,
    GetUserByEmailRequest,
    ListApiKeysRequest,
    RegenerateApiKeyRequest,
    RevokeApiKeyRequest,
    UpdateUserRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ChangePasswordRequest as GrpcChangePasswordRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from pydantic import BaseModel

from api_gateway.config import settings
from api_gateway.context_delivery import read_limits, write_limits
from api_gateway.dependencies import require_permission
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.origin import council_origin
from api_gateway.schemas.auth import UserInfo
from api_gateway.schemas.users import (
    ApiKeyCreatedResponse,
    ApiKeyListResponse,
    ApiKeyResponse,
    ChangePasswordRequest,
    ContextDeliveryLimits,
    SetContextDeliveryLimits,
)
from api_gateway.timestamps import timestamp_to_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/profile", tags=["profile"])

# ADR-120 — the owner's decision on what `settings:profile` governs. One's own API keys: listing
# them is `view`; creating, revoking and regenerating one, deleting the revoked ones — and
# switching draft mode — is `edit`.
# One's own profile and password are NOT gated: nobody may be refused their own account.
_keys_view = Depends(require_permission(
    "settings", "profile", "view",
    denial_detail="Listing your API keys needs the Profile · View permission",
))
_keys_edit = Depends(require_permission(
    "settings", "profile", "edit",
    denial_detail="Managing your API keys and draft mode needs the Profile · Edit permission",
))
# The same grant, named for what it refuses here (ADR-149).
_limits_edit = Depends(require_permission(
    "settings", "profile", "edit",
    denial_detail="Changing your context-delivery limits needs the Profile · Edit permission",
))


def _council_url(scheme: str, host: str) -> str:
    return f"{scheme or 'https'}://{host}" if host else "https://<COUNCIL_HOST>"


def _hooks_install_command(token: str, *, scheme: str, host: str) -> str:
    """Build the copy-paste command that installs AI Council on a Linux or macOS machine.

    The developer runs it on their work/remote machine: it fetches the loader
    ``install-hooks.sh`` (download mode), which runs the hook program's ``install`` against
    this Council under the developer's key. Automates §13 of docs/setup-guide.md.

    ``scheme``/``host`` come from :func:`council_origin` — the origin the user
    actually reached Council at. An empty ``host`` renders a ``<COUNCIL_HOST>``
    placeholder the developer fills in by hand.

    ``sh``, not ``bash``: the loader is POSIX sh, and a machine with no bash (Alpine) is served
    too (HK-D8). Unlike the VM snippet in ``routes/vms.py`` this is the single-level
    ``sh -c "$(curl …)"`` form: no ``sudo`` (Council installs into the user's own home) and no
    ``\\$`` escaping (the command substitution result is used verbatim as the argument to
    ``sh -c``, not re-scanned).

    ``|| echo exit 22`` is load-bearing: a substitution's exit status is lost, so without it a
    failed fetch (404, Council unreachable) runs ``sh -c ""`` and the command exits 0 having
    installed nothing (defect ea4d28a9). With it, ``sh`` runs ``exit 22`` instead.
    """
    origin = _council_url(scheme, host)
    return (
        f"AI_COUNCIL_API_TOKEN={token} AI_COUNCIL_URL={origin} "
        f'sh -c "$(curl -fsSL {origin}/install-hooks.sh || echo exit 22)"'
    )


def _hooks_install_command_windows(token: str, *, scheme: str, host: str) -> str:
    """The same for Windows, in PowerShell: the two variables for this session, then the loader
    ``install-hooks.ps1`` piped into ``iex`` — the way Claude Code itself is installed there, and
    not stopped by the execution policy (measured 2026-11-26). Values are single-quoted, so
    PowerShell expands nothing in them."""
    origin = _council_url(scheme, host)

    def quoted(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    return (
        f"$env:AI_COUNCIL_API_TOKEN={quoted(token)}; $env:AI_COUNCIL_URL={quoted(origin)}; "
        f"irm {origin}/install-hooks.ps1 | iex"
    )


def _key_to_response(k: ApiKeyInfo) -> ApiKeyResponse:
    return ApiKeyResponse(
        id=k.id,
        name=k.name,
        key_prefix=k.key_prefix,
        is_active=k.is_active,
        created_at=timestamp_to_iso(k.created_at),
        last_used_at=timestamp_to_iso(k.last_used_at),
    )


@router.get("", response_model=UserInfo)
async def get_profile(request: Request) -> UserInfo:
    """Get current user's profile."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_user_by_email(
            GetUserByEmailRequest(email=request.state.user_email)
        )
    except GRPCError as exc:
        logger.exception("gRPC error fetching profile")
        raise grpc_error_to_http_text(exc) from exc

    if not resp.found:
        raise HTTPException(status_code=404, detail="User not found")

    draft_mode = False
    if resp.user.settings_json:
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            draft_mode = bool(json.loads(resp.user.settings_json).get("draft_mode", False))

    return UserInfo(
        id=resp.user.id,
        email=resp.user.email,
        name=resp.user.name,
        role=resp.user.role or "user",
        draft_mode=draft_mode,
    )


@router.post("/change-password")
async def change_password(request: Request, body: ChangePasswordRequest) -> dict:
    """Change own password."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.change_password(
            GrpcChangePasswordRequest(
                user_id=request.state.user_id,
                old_password=body.old_password,
                new_password=body.new_password,
            )
        )
    except GRPCError as exc:
        logger.exception("gRPC error changing password")
        raise grpc_error_to_http_text(exc) from exc

    if not resp.success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=resp.error_detail or "Password change failed",
        )
    return {"detail": "Password changed successfully"}


@router.get("/api-keys", response_model=ApiKeyListResponse, dependencies=[_keys_view])
async def list_api_keys(request: Request) -> ApiKeyListResponse:
    """List own API keys."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_api_keys(
            ListApiKeysRequest(user_id=request.state.user_id)
        )
    except GRPCError as exc:
        logger.exception("gRPC error listing API keys")
        raise grpc_error_to_http_text(exc) from exc

    return ApiKeyListResponse(
        keys=[_key_to_response(k) for k in resp.keys],
    )


@router.post(
    "/api-keys", response_model=ApiKeyCreatedResponse, status_code=201, dependencies=[_keys_edit],
)
async def create_api_key(request: Request, name: str = "default") -> ApiKeyCreatedResponse:
    """Create a new API key. The raw key is returned only once."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.create_api_key(
            CreateApiKeyRequest(
                user_id=request.state.user_id,
                name=name,
                # ADR-041 phase 4.3: bind the key to the creator's active company.
                company_id=getattr(request.state, "company_id", "") or "",
            )
        )
    except GRPCError as exc:
        logger.exception("gRPC error creating API key")
        raise grpc_error_to_http_text(exc) from exc

    scheme, host = council_origin(request, settings)
    return ApiKeyCreatedResponse(
        id=resp.key.id,
        name=resp.key.name,
        key_prefix=resp.key.key_prefix,
        raw_key=resp.raw_key,
        install_command=_hooks_install_command(resp.raw_key, scheme=scheme, host=host),
        install_command_windows=_hooks_install_command_windows(resp.raw_key, scheme=scheme, host=host),
    )


# Declared before `/api-keys/{key_id}`: routes match in order, and that one would read the
# literal `revoked` as a key id.
@router.delete("/api-keys/revoked", dependencies=[_keys_edit])
async def delete_revoked_api_keys(request: Request) -> dict:
    """Permanently delete the caller's revoked API keys; live keys stay."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.delete_revoked_api_keys(
            DeleteRevokedApiKeysRequest(user_id=request.state.user_id)
        )
    except GRPCError as exc:
        logger.exception("gRPC error deleting revoked API keys")
        raise grpc_error_to_http_text(exc) from exc

    return {"deleted": resp.deleted}


@router.delete("/api-keys/{key_id}", dependencies=[_keys_edit])
async def revoke_api_key(request: Request, key_id: str) -> dict:
    """Revoke one of the caller's own API keys; anyone else's answers 404."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.revoke_api_key(
            RevokeApiKeyRequest(key_id=key_id, user_id=request.state.user_id)
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="API key not found",
            ) from exc
        logger.exception("gRPC error revoking API key")
        raise grpc_error_to_http_text(exc) from exc

    if resp.already_revoked:
        return {"detail": "API key was already revoked", "already_revoked": True}
    return {"detail": "API key revoked", "already_revoked": False}


@router.post(
    "/api-keys/regenerate", response_model=ApiKeyCreatedResponse, dependencies=[_keys_edit],
)
async def regenerate_api_key(request: Request, name: str = "default") -> ApiKeyCreatedResponse:
    """Revoke all existing API keys and create a new one."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.regenerate_api_key(
            RegenerateApiKeyRequest(
                user_id=request.state.user_id,
                name=name,
                company_id=getattr(request.state, "company_id", "") or "",
            )
        )
    except GRPCError as exc:
        logger.exception("gRPC error regenerating API key")
        raise grpc_error_to_http_text(exc) from exc

    scheme, host = council_origin(request, settings)
    return ApiKeyCreatedResponse(
        id=resp.key.id,
        name=resp.key.name,
        key_prefix=resp.key.key_prefix,
        raw_key=resp.raw_key,
        install_command=_hooks_install_command(resp.raw_key, scheme=scheme, host=host),
        install_command_windows=_hooks_install_command_windows(resp.raw_key, scheme=scheme, host=host),
    )


# --- Draft mode ---


class DraftModeToggle(BaseModel):
    """Toggle draft mode on or off."""

    enabled: bool


@router.put("/draft-mode", dependencies=[_keys_edit])
async def toggle_draft_mode(request: Request, body: DraftModeToggle) -> dict:
    """Toggle draft mode for the current user.

    Updates the user's settings in state-service. The new draft_mode value
    will be embedded in the next JWT token (on refresh or re-login).
    """
    grpc_pool = request.app.state.grpc_pool
    settings_patch = json.dumps({"draft_mode": body.enabled})
    try:
        await grpc_pool.state.update_user(
            UpdateUserRequest(
                id=request.state.user_id,
                settings_json=settings_patch,
            )
        )
    except GRPCError as exc:
        logger.exception("gRPC error toggling draft mode")
        raise grpc_error_to_http_text(exc) from exc

    return {"draft_mode": body.enabled}


# --- Context delivery (ADR-149) ---


@router.get("/context-delivery", response_model=ContextDeliveryLimits)
async def get_context_delivery(request: Request) -> ContextDeliveryLimits:
    """One's own context-delivery limits — what the hooks may push into an agent's context.

    Never refused: mcp-server reads this with the token of the person's hooks before it renders what
    they deliver, and an unanswered read means "no limits" to it — a person who set a limit would
    silently not get it.
    """
    return await read_limits(request.app.state.grpc_pool, request.state.user_id)


@router.put(
    "/context-delivery", response_model=ContextDeliveryLimits, dependencies=[_limits_edit],
)
async def put_context_delivery(
    request: Request, body: SetContextDeliveryLimits,
) -> ContextDeliveryLimits:
    """Replace one's own limits. Running sessions pick them up within a minute (mcp-server's cache)."""
    return await write_limits(request.app.state.grpc_pool, request.state.user_id, body)
