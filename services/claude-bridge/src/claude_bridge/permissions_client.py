"""What a user may do in a project's AI Chat, from their RBAC grants (ADR-050, ADR-120).

WHAT THIS DOES NOT DECIDE: whether the caller may see the project at all. That is the
gateway's answer, obtained by resolving the project with the caller's token
(``ProjectResolver``) before this is asked; a ``*``-scoped grant matches ANY project id, so
this module alone would say yes to a project of another company.

Three questions, one read. The bridge is where two of them must be answered, because the
gateway never sees the actions they gate: may the person open the chat (``chat:view``), may
they run a turn — ``claude`` on the host, whose rows reach the gateway only later through a
durable outbox (``chat:edit``) — and which profile the turn runs under (``chat:operate``: may
it POST to a remote API, download a file), which selects the permission decider and the
system prompt when the session is registered.

So we ask the gateway the same question its own UI asks — ``GET
/api/v1/auth/me/permissions`` — with the user's token. Roles are dynamic rows created per
company, so there is no role NAME to hard-code; the grants are the contract.

The deny-override lattice is NOT reimplemented here: the payload is mapped onto
:class:`ai_council_shared.authz_resolution.Grant` and resolved by the same ``is_allowed``
the gateway uses, after the same bypasses — platform admin, company manager, then project
owner. The owner bypass opens view and edit only: the operator profile is a full shell on
the host, and owning a project does not hand that out.

Nothing is guessed: a failed lookup (gateway unreachable, non-200, malformed body) answers
``None`` — "could not tell" — which the bridge reports as a retryable refusal, never as a
missing grant and never as permission.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Protocol

import httpx
from ai_council_shared.authz_resolution import Grant, is_allowed

from claude_bridge.chat_policy import ANALYST, OPERATOR, ChatProfile

logger = logging.getLogger(__name__)

_PROJECT_FEATURE = "project_feature"
_CHAT_FEATURE = "chat"
_VIEW_ACTION = "view"
_EDIT_ACTION = "edit"
_OPERATE_ACTION = "operate"


@dataclass(frozen=True)
class ChatAccess:
    """What one user may do in one project's AI Chat."""

    view: bool
    edit: bool
    profile: ChatProfile


class _HttpResponse(Protocol):
    @property
    def status_code(self) -> int: ...
    def json(self) -> object: ...


class _HttpClient(Protocol):
    """The slice of ``httpx.AsyncClient`` this module uses (kept for tests).

    ``headers`` is keyword-only because that is how ``httpx.AsyncClient.get``
    declares it — a positional parameter here would make the real client fail to
    satisfy the protocol.
    """

    async def get(self, url: str, *, headers: dict[str, str]) -> _HttpResponse: ...


@dataclass
class _CacheEntry:
    access: ChatAccess  # what the GRANTS say; ownership is applied on each read
    expires_at: float


class PermissionsClient:
    """Asks the gateway what a user may do in a project's AI Chat."""

    def __init__(self, api_gateway_url: str, cache_ttl: float = 60.0) -> None:
        self._api_gateway_url = api_gateway_url.rstrip("/")
        self._cache_ttl = cache_ttl
        self._cache: dict[tuple[str, str], _CacheEntry] = {}
        # Lazily constructed so the test suite doesn't build a real network
        # client at import time (mirrors ProjectResolver).
        self._client: _HttpClient | None = None

    async def chat_access(
        self, user_token: str, user_id: str, project_id: str, *, is_owner: bool,
    ) -> ChatAccess | None:
        """What the user may do in this project's chat, or ``None`` when it could not be read.

        The cache is keyed by ``(user_id, project_id)`` — never by project alone, which would
        hand one user's grants to the next user of the same project — and holds only what the
        grants say. Ownership is the caller's fact about this project and is applied on every
        read. Only successful lookups are cached: an outage must not pin an answer for the TTL.
        """
        key = (user_id, project_id)
        cached = self._cache.get(key)
        if cached and cached.expires_at > time.monotonic():
            return _with_owner(cached.access, is_owner)

        payload = await self._fetch(user_token)
        if payload is None:
            return None
        access = _access_from_payload(payload, project_id)
        if access is None:
            return None
        self._cache[key] = _CacheEntry(
            access=access, expires_at=time.monotonic() + self._cache_ttl,
        )
        return _with_owner(access, is_owner)

    async def _fetch(self, user_token: str) -> object | None:
        """The effective-permissions payload, or ``None`` on any failure."""
        url = f"{self._api_gateway_url}/api/v1/auth/me/permissions"
        try:
            client = await self._get_client()
            response = await client.get(
                url, headers={"Authorization": f"Bearer {user_token}"},
            )
            if response.status_code != httpx.codes.OK:
                logger.warning(
                    "Chat access lookup returned %s — refusing until it can be read",
                    response.status_code,
                )
                return None
            return response.json()
        except Exception:  # noqa: BLE001 — any failure means "could not tell"
            logger.warning(
                "Chat access lookup failed — refusing until it can be read", exc_info=True,
            )
            return None

    async def _get_client(self) -> _HttpClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        return self._client

    async def aclose(self) -> None:
        """Close the shared client; called on bridge shutdown."""
        if isinstance(self._client, httpx.AsyncClient):
            await self._client.aclose()
        self._client = None


def _with_owner(access: ChatAccess, is_owner: bool) -> ChatAccess:
    """The owner bypass: view and edit, never the operator profile (see the module docstring)."""
    if not is_owner:
        return access
    return ChatAccess(view=True, edit=True, profile=access.profile)


def _access_from_payload(payload: object, project_id: str) -> ChatAccess | None:
    """Apply the gateway's own bypass rules, then its deny-override lattice.

    ``None`` when the body is not the shape the gateway sends — unreadable is not "no grants".
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("is_platform_admin") or payload.get("is_company_manager"):
        return ChatAccess(view=True, edit=True, profile=OPERATOR)

    permissions = payload.get("permissions")
    if not isinstance(permissions, list):
        return None

    grants = [
        Grant(
            resource_type=str(item.get("resource_type", "")),
            scope_id=str(item.get("scope_id", "")),
            feature=str(item.get("feature", "")),
            action=str(item.get("action", "")),
            effect=1 if item.get("allow") else 0,
        )
        for item in permissions
        if isinstance(item, dict)
    ]
    return ChatAccess(
        view=is_allowed(grants, _PROJECT_FEATURE, project_id, _CHAT_FEATURE, _VIEW_ACTION),
        edit=is_allowed(grants, _PROJECT_FEATURE, project_id, _CHAT_FEATURE, _EDIT_ACTION),
        profile=(
            OPERATOR
            if is_allowed(grants, _PROJECT_FEATURE, project_id, _CHAT_FEATURE, _OPERATE_ACTION)
            else ANALYST
        ),
    )


__all__ = ["ChatAccess", "PermissionsClient"]
