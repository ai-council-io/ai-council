"""Per-user forge OAuth-app credential management (M4) — thin proxy.

REST surface under ``/api/v1/auth/forge`` that lets a permitted user manage
THEIR OWN GitLab OAuth-application credentials (client_id / client_secret).

Why per-user: a GitLab OAuth application is registered by the user on their
own GitLab instance and hands out a (client_id, client_secret) pair. Council
stores that pair per (user, provider) so each user drives the OAuth flow with
their own app. GitHub stays deployment-level (a single GitHub App), so its
credentials live in ``system_config`` and are managed via the admin surface,
not here.

Security invariants:
* The stored ``client_secret`` is NEVER surfaced back to the browser. The
  state RPC returns the decrypted secret for INTERNAL callers (forge-service
  resolving creds to drive the flow); the gateway read path drops it and
  exposes only ``has_secret``.
* Gated on ``settings:forge_providers`` — reads require ``view``, writes
  require ``edit`` (ADR-041).

No business logic lives here beyond shape translation — per the
``no-smart-api-gateway`` convention.
"""
from __future__ import annotations

import logging
from urllib.parse import urlparse

from ai_council_proto.ai_council.forge.v1 import (
    ConnectWithTokenRequest,
    DisconnectForgeRequest,
    GetRequestedScopesRequest,
    TestProviderConnectionRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    DeleteForgeCredentialRequest,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    UpsertForgeCredentialRequest,
)
from ai_council_shared.forge_errors import ForgeFailure
from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS, forge_provider
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from grpclib import GRPCError
from pydantic import BaseModel, Field, field_validator

from api_gateway.dependencies import require_permission
from api_gateway.grpc_errors import PRECONDITION_IS_412, grpc_error_to_http_text
from api_gateway.routes.forge_connection import connection_dto
from api_gateway.routes.forge_redirect import forge_redirect_uri

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth/forge", tags=["forge"])

# ADR-041: managing a user's own forge OAuth-app credentials is the
# ``settings:forge_providers`` area — reads require ``view``, writes ``edit``.
_view = Depends(require_permission("settings", "forge_providers", "view"))
_edit = Depends(require_permission("settings", "forge_providers", "edit"))
# Connecting a forge is the ``settings:forges`` area, as on the OAuth routes.
_connect = Depends(require_permission("settings", "forges", "edit"))

# The shared forge list itself (ADR-213), not a copy of it.
_KNOWN_PROVIDERS: frozenset[str] = FORGE_PROVIDER_KEYS


class ForgeCredentialUpsert(BaseModel):
    """Body for ``PUT /{provider}/credentials``.

    ``client_id``/``client_secret`` are required and non-empty — a GitLab OAuth
    app hands them out as a pair, so one without the other is a client error
    (422).

    ``base_url`` is the instance that ISSUED the application, saved with it
    because a GitLab client_id is meaningless on any other instance. Optional
    here only so GitHub (App installation model, no per-user instance) can omit
    it; state-service rejects a gitlab upsert without one.
    """

    client_id: str = Field(..., min_length=1)
    client_secret: str = Field(..., min_length=1)
    base_url: str = Field(default="")

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, v: str) -> str:
        return _http_origin(v)


class ForgeTokenConnect(BaseModel):
    """Body for ``PUT /{provider}/token`` — a token the person pasted (ADR-213).

    ``base_url`` empty means the forge's one public address where it has one (Bitbucket
    Cloud); a self-hosted instance names itself. ``token`` is write-only: no response ever
    carries it. ``token_login`` is the login the token is signed with where the forge wants
    one beside it — Bitbucket Cloud: the Atlassian account email; forge-service asks for it
    by the edition the address names, and ignores it elsewhere.
    """

    base_url: str = Field(default="")
    token: str = Field(..., min_length=1)
    token_login: str = Field(default="", max_length=320)

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, v: str) -> str:
        return _http_origin(v)


def _http_origin(v: str) -> str:
    """Reject anything that is not an http(s) origin.

    Caught here rather than at the first authorize so the user learns at save time, not
    from the forge's error page — the failure mode this whole change exists to remove.
    """
    if not v:
        return v
    parsed = urlparse(v)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("base_url must be an http(s) URL, e.g. https://git.example.com")
    return v.rstrip("/")


def _require_provider(provider: str) -> None:
    """Reject unknown providers at the HTTP seam (400)."""
    if provider not in _KNOWN_PROVIDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported provider '{provider}'. "
                   f"Expected one of {sorted(_KNOWN_PROVIDERS)}.",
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
    reason = ForgeFailure.from_message(exc.message)
    if reason is not None:
        exc = GRPCError(exc.status, reason.guidance)
    return grpc_error_to_http_text(exc, overrides=PRECONDITION_IS_412)


@router.get("/{provider}/credentials", dependencies=[_view])
async def get_forge_credentials(
    request: Request,
    provider: str = Path(...),
) -> dict[str, object]:
    """Return the user's forge OAuth-app config the UI needs to render.

    ``client_secret`` is deliberately absent — the browser learns only whether
    a secret is stored (``has_secret``).
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    user_id = request.state.user_id
    try:
        cred = await pool.state.get_forge_credential(
            GetForgeCredentialRequest(user_id=user_id, provider=provider),
        )
        # What the person grants is what forge-service's redirect asks for at this instance.
        scopes = await pool.forge.get_requested_scopes(
            GetRequestedScopesRequest(provider=provider, instance_url=cred.entry.base_url),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    entry = cred.entry
    # NEVER include ``cred.client_secret`` — internal-only field.
    return {
        "configured": _complete(cred, provider),
        # "oauth_app" or "personal_token" (ADR-213); "" when there is no row.
        "auth_method": (entry.auth_method or "oauth_app") if cred.found else "",
        "client_id": entry.client_id,
        "has_secret": bool(entry.has_secret),
        "base_url": entry.base_url,
        "redirect_uri": forge_redirect_uri(provider),
        "scopes": scopes.scopes,
    }


def _complete(cred: GetForgeCredentialResponse, provider: str) -> bool:
    """Whether the row is COMPLETE, not merely present.

    A GitLab application without its instance cannot be used, and reporting it as configured
    is what let a user save an app, see a green badge, and still find Connect disabled — the
    screen contradicted itself because this flag and ``providers/status`` (which goes through
    the resolver) disagreed. A pasted-token row (ADR-213) has no application by design; it
    is complete when it names its instance.
    """
    entry = cred.entry
    has_instance = bool(entry.base_url) or not forge_provider(provider).needs_instance_url
    if entry.auth_method == "personal_token":
        return cred.found and has_instance
    return bool(cred.found and entry.client_id and entry.has_secret and has_instance)


@router.put("/{provider}/token", dependencies=[_edit, _connect])
async def put_forge_token(
    request: Request,
    body: ForgeTokenConnect,
    provider: str = Path(...),
) -> dict[str, object]:
    """Connect the forge with a token the person pasted (ADR-213).

    Two grants, because it is two acts at once: owning a credential of one's own
    (``settings:forge_providers:edit`` — the forge's on/off switch for a user) and connecting
    (``settings:forges:edit``). forge-service judges the address, then asks the forge with the
    token, before anything is stored. The token is never echoed back.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.connect_with_token(ConnectWithTokenRequest(
            user_id=request.state.user_id, provider=provider,
            base_url=body.base_url, token=body.token, token_login=body.token_login,
        ))
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc
    return {"connection": connection_dto(resp.connection)}


@router.put("/{provider}/credentials", dependencies=[_edit])
async def put_forge_credentials(
    request: Request,
    body: ForgeCredentialUpsert,
    provider: str = Path(...),
) -> dict[str, object]:
    """Upsert the caller's forge OAuth-app credentials.

    Never echoes the secret back — returns only that one is now stored.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.state.upsert_forge_credential(
            UpsertForgeCredentialRequest(
                user_id=request.state.user_id,
                provider=provider,
                client_id=body.client_id,
                client_secret=body.client_secret,
                base_url=body.base_url,
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    return {
        "configured": True,
        "client_id": resp.entry.client_id,
        "has_secret": True,
        "base_url": resp.entry.base_url,
    }


@router.delete("/{provider}/credentials", dependencies=[_edit])
async def delete_forge_credentials(
    request: Request,
    provider: str = Path(...),
) -> dict[str, bool]:
    """Delete the caller's forge OAuth-app credentials and drop its token.

    The OAuth app and the user's token are a pair: once the app is deleted the
    stored token can no longer be refreshed. We disconnect the forge (revoke +
    drop the token) FIRST — while the credential still exists — then delete the
    credential. Ordering is load-bearing: ``disconnect_forge`` rebuilds the
    GitLab flow from the per-user creds to revoke the token, so it only works
    while those creds are present. If we deleted the credential first, the
    credential resolver would return None, the disconnect would fail
    FAILED_PRECONDITION, and the ``user_oauth_token`` row would be orphaned
    (never revoked, un-refreshable). Token cleanup is best-effort — if the user
    was never connected (or forge-service is unreachable) we log the cause (per
    "log the cause before degrading") and still delete the credential.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    user_id = request.state.user_id

    # Disconnect BEFORE deleting the credential: disconnect_forge resolves the
    # per-user creds to drive the token revoke, so it must run while they still
    # exist. Best-effort — a not-connected user or an unreachable forge-service
    # must not block the credential delete.
    try:
        await pool.forge.disconnect_forge(
            DisconnectForgeRequest(user_id=user_id, provider=provider),
        )
    except GRPCError:
        logger.warning(
            "forge disconnect before credential delete failed "
            "(provider=%s, user=%s); token may already be gone or the user "
            "was not connected",
            provider, user_id, exc_info=True,
        )

    try:
        resp = await pool.state.delete_forge_credential(
            DeleteForgeCredentialRequest(user_id=user_id, provider=provider),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    return {"deleted": bool(resp.deleted)}


@router.post("/{provider}/credentials/test", dependencies=[_view])
async def test_forge_credentials(
    request: Request,
    provider: str = Path(...),
) -> dict[str, object]:
    """Dry-run the caller's configured credentials against the provider."""
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.test_provider_connection(
            TestProviderConnectionRequest(
                provider=provider,
                user_id=request.state.user_id,
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    return {"ok": bool(resp.ok), "error_message": resp.error_message}
