"""Per-user ticket-system key management (ADR-056, ADR-173) — thin proxy.

REST surface under ``/api/v1/auth/ticketing`` that lets a permitted user manage
THEIR OWN ticketing credentials — the ticket-source analogue of
``google_credentials`` / ``forge_credentials``. A credential is the ``base_url``, the
``api_key`` — a Redmine API key, a GitHub personal access token, a Jira API token or
personal access token — and, where the tracker asks for it beside the secret, the
``account`` it signs in as (the Atlassian account's email for Jira Cloud; not a secret,
shown like the address). The key IS the token (no OAuth flow), so — unlike forge/google
— there is nothing to disconnect/revoke on delete. The providers are
``ai_council_shared.ticket_providers``.

Security invariants (identical to google/forge):
* The stored ``api_key`` is NEVER surfaced to the browser — the state RPC
  returns the decrypted key for INTERNAL callers (ticketing-service running the
  poll); the gateway read path drops it and exposes only ``has_key``.
* Gated on the dedicated ``settings:ticket_sources`` area — reads/test ``view``,
  writes ``edit``.

No business logic beyond shape translation (``no-smart-api-gateway``).
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    DeleteTicketCredentialRequest,
    GetTicketCredentialRequest,
    UpsertTicketCredentialRequest,
)
from ai_council_proto.ai_council.ticketing.v1 import ListProvidersRequest, TestConnectionRequest
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from grpclib import GRPCError
from pydantic import BaseModel, Field

from api_gateway.dependencies import require_permission
from api_gateway.grpc_errors import PRECONDITION_IS_412, grpc_error_to_http_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth/ticketing", tags=["ticketing"])

# The ``settings:ticket_sources`` area (see module docstring): reads/test require
# ``view``, writes ``edit``.
_view = Depends(require_permission("settings", "ticket_sources", "view"))
_edit = Depends(require_permission("settings", "ticket_sources", "edit"))

# The shared list itself, not a copy of it (ADR-173) — see
# tests/unit/test_shared/test_ticket_providers_are_one_list.py.
_KNOWN_PROVIDERS: frozenset[str] = TICKET_PROVIDER_KEYS


class TicketCredentialUpsert(BaseModel):
    """Body for ``PUT /{provider}/credentials``.

    ``base_url`` and ``api_key`` are required and non-empty — one without the other is a
    client error. For GitHub the address is the API's (``https://api.github.com``, or a
    GitHub Enterprise ``…/api/v3``), which the settings form pre-fills from the provider
    list. ``account`` is optional: whether a tracker needs one depends on the tracker
    (Jira Cloud does, Jira Data Center does not), which ticketing-service judges when the
    credential is tested — not this proxy.
    """

    base_url: str = Field(..., min_length=1)
    api_key: str = Field(..., min_length=1)
    account: str = ""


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
    return grpc_error_to_http_text(exc, overrides=PRECONDITION_IS_412)


@router.get("/providers", dependencies=[_view])
async def list_ticket_providers(request: Request) -> dict[str, list[str]]:
    """The trackers this build of ticketing-service reads, in the server's order (ADR-230).

    The settings page and the bind dialog offer only these; a tracker the shared list names
    and the build cannot read is not offered. A service that did not answer is a status,
    never an empty list — "this build reads nothing" and "we could not ask" differ.
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.ticketing.list_providers(ListProvidersRequest())
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc
    return {"providers": list(resp.providers)}


@router.get("/{provider}/credentials", dependencies=[_view])
async def get_ticket_credentials(
    request: Request, provider: str = Path(...),
) -> dict[str, object]:
    """Return the user's ticketing config the UI renders — never the api_key."""
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        cred = await pool.state.get_ticket_credential(
            GetTicketCredentialRequest(
                user_id=request.state.user_id, provider=provider,
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc

    entry = cred.entry
    # NEVER include ``cred.api_key`` — internal-only field.
    return {
        "configured": bool(cred.found),
        "base_url": entry.base_url,
        "account": entry.account,
        "has_key": bool(entry.has_key),
    }


@router.put("/{provider}/credentials", dependencies=[_edit])
async def put_ticket_credentials(
    request: Request, body: TicketCredentialUpsert, provider: str = Path(...),
) -> dict[str, object]:
    """Upsert the caller's ticketing credentials. Never echoes the key back."""
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.state.upsert_ticket_credential(
            UpsertTicketCredentialRequest(
                user_id=request.state.user_id,
                provider=provider,
                base_url=body.base_url,
                api_key=body.api_key,
                account=body.account,
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc
    return {
        "configured": True,
        "base_url": resp.entry.base_url,
        "account": resp.entry.account,
        "has_key": True,
    }


@router.delete("/{provider}/credentials", dependencies=[_edit])
async def delete_ticket_credentials(
    request: Request, provider: str = Path(...),
) -> dict[str, bool]:
    """Delete the caller's ticketing credentials.

    Unlike forge/google there is no OAuth token to revoke first (the key IS the
    token, held only inside this row), so the delete is a single hop.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.state.delete_ticket_credential(
            DeleteTicketCredentialRequest(
                user_id=request.state.user_id, provider=provider,
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc
    return {"deleted": bool(resp.deleted)}


@router.post("/{provider}/credentials/test", dependencies=[_view])
async def test_ticket_credentials(
    request: Request, provider: str = Path(...),
) -> dict[str, object]:
    """Live probe of the caller's ticketing connection (instance-level).

    ticketing-service does not raise for a bad or missing KEY — it returns the
    ``TicketSourceStatus`` vocabulary (OK / NO_CREDENTIAL / UNAUTHORIZED /
    FORBIDDEN / NOT_FOUND / UNREACHABLE), which we pass straight through.

    It DOES raise when the stored ``base_url`` never reaches a fetch at all, and
    the two cases ask the caller for opposite things — so `_map_grpc_to_http`
    carries them apart rather than flattening both into one banner:

    * ``FAILED_PRECONDITION`` → 412. The address is refused by the outbound guard;
      the message names the host, what it resolved to, and the env var that would
      permit it. The caller fixes this.
    * ``UNAVAILABLE`` → 503. Our resolver did not answer, which says nothing about
      the address. The caller waits.

    Both carry the guard's own sentence as ``detail``. Before 2026-09-10 they were
    one uncaught exception and reached the browser as 500 "Internal Server Error",
    which is what sent an operator to check a URL that was correct.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.ticketing.test_connection(
            TestConnectionRequest(
                user_id=request.state.user_id,
                provider=provider,
                project_identifier="",
            ),
        )
    except GRPCError as exc:
        raise _map_grpc_to_http(exc) from exc
    return {
        "status": resp.status.status,
        "operational": bool(resp.status.operational),
        "message": resp.status.message,
    }
