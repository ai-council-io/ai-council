"""The Profile page's API keys and draft mode answer to `settings:profile` — ADR-120.

WHAT THIS DOES NOT COVER. Who ends up holding the grant after an upgrade: migration 0010 gives
`profile:view` and `profile:edit` to every live global role, so a member whose only roles are
project roles — or who has none — loses API-key management until an admin gives them a global
role with Profile. That is pinned against Postgres (`tests/integration/
test_authz_idle_grants_wired.py`) and named in the migration's docstring with its measurement.

Before, `profile:view` and `profile:edit` could be ticked in the role matrix and nothing changed:
every route below asked only that the caller was signed in. The owner's decision fixes what each
grant is for:

  profile:view   list one's own API keys
  profile:edit   create, revoke or regenerate one; delete the revoked ones; switch draft mode
  (no grant)     read one's own profile, change one's own password — nobody can be refused that
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.routes.profile import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions


@dataclass
class _Key:
    id: str = "key-1"
    name: str = "default"
    key_prefix: str = "aic_test"
    is_active: bool = True
    created_at: object = None
    last_used_at: object = None


@dataclass
class _CreateKeyResp:
    raw_key: str = "aic_test"
    key: _Key = field(default_factory=_Key)


def _app() -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_user_by_email = AsyncMock(return_value=SimpleNamespace(found=False, user=None))
    state.change_password = AsyncMock(return_value=SimpleNamespace(success=True, error_detail=""))
    state.list_api_keys = AsyncMock(return_value=SimpleNamespace(keys=[_Key()]))
    state.create_api_key = AsyncMock(return_value=_CreateKeyResp())
    state.revoke_api_key = AsyncMock(return_value=SimpleNamespace(already_revoked=False))
    state.delete_revoked_api_keys = AsyncMock(return_value=SimpleNamespace(deleted=0))
    state.regenerate_api_key = AsyncMock(return_value=_CreateKeyResp())
    state.update_user = AsyncMock(return_value=SimpleNamespace(user=SimpleNamespace()))
    pool.state = state
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        request.state.user_email = "u@example.com"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


@dataclass(frozen=True)
class _Route:
    name: str
    method: str
    path: str
    body: dict[str, Any] | None
    action: str
    rpc: str


GATED = [
    _Route("list keys", "GET", "/api/v1/profile/api-keys", None, "view", "list_api_keys"),
    _Route("create key", "POST", "/api/v1/profile/api-keys", None, "edit", "create_api_key"),
    _Route("revoke key", "DELETE", "/api/v1/profile/api-keys/key-1", None, "edit", "revoke_api_key"),
    _Route(
        "delete revoked keys", "DELETE", "/api/v1/profile/api-keys/revoked", None, "edit",
        "delete_revoked_api_keys",
    ),
    _Route("regenerate key", "POST", "/api/v1/profile/api-keys/regenerate", None, "edit", "regenerate_api_key"),
    _Route("draft mode", "PUT", "/api/v1/profile/draft-mode", {"enabled": True}, "edit", "update_user"),
    _Route(
        "context-delivery limits", "PUT", "/api/v1/profile/context-delivery",
        {"rules_per_prompt": 2000}, "edit", "update_user",
    ),
]


def _profile(action: str) -> Grant:
    return Grant(resource_type="settings", scope_id="", feature="profile", action=action, effect=1)


async def _status(app: FastAPI, method: str, path: str, body: dict[str, Any] | None) -> int:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return (await client.request(method, path, json=body)).status_code


@pytest.mark.asyncio
@pytest.mark.parametrize("route", GATED, ids=lambda r: r.name)
class TestEachGatedRoute:
    async def test_no_grant_is_refused_before_anything_is_done(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=())
        app, pool = _app()
        assert await _status(app, route.method, route.path, route.body) == 403
        getattr(pool.state, route.rpc).assert_not_awaited()

    async def test_its_grant_is_enough(self, route: _Route, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, grants=(_profile(route.action),))
        app, pool = _app()
        assert await _status(app, route.method, route.path, route.body) < 400
        getattr(pool.state, route.rpc).assert_awaited()

    async def test_the_other_profile_grant_is_not(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        other = "edit" if route.action == "view" else "view"
        stub_permissions(monkeypatch, grants=(_profile(other),))
        app, pool = _app()
        assert await _status(app, route.method, route.path, route.body) == 403
        getattr(pool.state, route.rpc).assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body", "rpc"),
    [
        ("GET", "/api/v1/profile", None, "get_user_by_email"),
        (
            "POST", "/api/v1/profile/change-password",
            {"old_password": "old-password", "new_password": "new-password-123"}, "change_password",
        ),
    ],
    ids=["profile", "change password"],
)
async def test_ones_own_profile_and_password_need_no_grant(
    method: str, path: str, body: dict[str, Any] | None, rpc: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control, and the owner's decision: nobody may be refused their own account."""
    stub_permissions(monkeypatch, grants=())
    app, pool = _app()
    assert await _status(app, method, path, body) != 403
    getattr(pool.state, rpc).assert_awaited()
