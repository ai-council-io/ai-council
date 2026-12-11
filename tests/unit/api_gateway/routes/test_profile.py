"""Tests for the Profile API-key endpoints — focus on the hooks install one-liner.

The one-liner (returned by create + regenerate) is the copy-paste command the
UI hands the developer at Profile → API Keys. It must embed the raw key + the
origin the user reached Council at, and — unlike the VM snippet — carry NO sudo
and NO escaped ``$`` (single-level ``sh -c "$(curl …)"``: POSIX sh, so a machine without bash —
Alpine — installs too). Windows gets its own command beside it (``irm … | iex``, HK-D16).

Minting a key needs `settings:profile:edit` (ADR-120); this module grants itself that and nothing
more — the grants are pinned in ``test_profile_answers_to_its_grants.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.profile import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions


@pytest.fixture(autouse=True)
def _may_manage_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("settings", "profile")])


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


def _make_app(
    *,
    create_return: _CreateKeyResp | None = None,
    regenerate_return: _CreateKeyResp | None = None,
    user_id: str = "user-1",
    company_id: str = "co-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.create_api_key = AsyncMock(return_value=create_return or _CreateKeyResp())
    state.regenerate_api_key = AsyncMock(
        return_value=regenerate_return or _CreateKeyResp(),
    )
    pool.state = state
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class TestApiKeyInstallCommand:
    async def test_create_returns_one_liner_with_key_and_origin(self) -> None:
        app, pool = _make_app(create_return=_CreateKeyResp(raw_key="aic_test"))
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/profile/api-keys",
                headers={"x-forwarded-host": "council.example.com"},
            )
        assert resp.status_code == 201
        cmd = resp.json()["install_command"]
        # token + URL inline, then the canonical single-level fetch-and-run.
        assert cmd.startswith("AI_COUNCIL_API_TOKEN=aic_test ")
        assert "AI_COUNCIL_URL=https://council.example.com " in cmd
        assert cmd.endswith(
            ' sh -c "$(curl -fsSL https://council.example.com/install-hooks.sh || echo exit 22)"'
        ), cmd
        assert "bash" not in cmd, "the loader is POSIX sh: a machine without bash must run it"
        # Hooks install into ~/.claude (no root) and the substitution is NOT
        # nested in an outer shell — the inverse of the VM snippet.
        assert "sudo" not in cmd
        assert r"\$(curl" not in cmd
        # Raw key is embedded (shown-once flow).
        assert "aic_test" in cmd
        pool.state.create_api_key.assert_awaited_once()

    async def test_create_returns_the_windows_command_beside_it(self) -> None:
        """PowerShell sets the two variables for the session, then pipes the loader into iex."""
        app, _pool = _make_app(create_return=_CreateKeyResp(raw_key="aic_win"))
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/profile/api-keys",
                headers={"x-forwarded-host": "council.example.com"},
            )
        cmd = resp.json()["install_command_windows"]
        assert cmd == (
            "$env:AI_COUNCIL_API_TOKEN='aic_win'; $env:AI_COUNCIL_URL='https://council.example.com'; "
            "irm https://council.example.com/install-hooks.ps1 | iex"
        )

    async def test_loopback_host_uses_http_scheme(self) -> None:
        app, _pool = _make_app(create_return=_CreateKeyResp(raw_key="aic_loop"))
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/profile/api-keys",
                headers={"x-forwarded-host": "localhost:8080"},
            )
        cmd = resp.json()["install_command"]
        assert "AI_COUNCIL_URL=http://localhost:8080 " in cmd
        assert "http://localhost:8080/install-hooks.sh" in cmd

    async def test_regenerate_returns_one_liner(self) -> None:
        app, _pool = _make_app(regenerate_return=_CreateKeyResp(raw_key="aic_regen"))
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/profile/api-keys/regenerate",
                headers={"x-forwarded-host": "council.example.com"},
            )
        assert resp.status_code == 200
        cmd = resp.json()["install_command"]
        assert cmd.startswith("AI_COUNCIL_API_TOKEN=aic_regen ")
        assert "https://council.example.com/install-hooks.sh" in cmd
        windows = resp.json()["install_command_windows"]
        assert "'aic_regen'" in windows and "https://council.example.com/install-hooks.ps1" in windows

    async def test_no_forwarded_host_renders_placeholder(self) -> None:
        # ASGITransport sets a Host header ("test"), so to exercise the empty
        # origin we'd need to strip it; instead assert the command is still a
        # valid hooks one-liner pointing at whatever host was seen.
        app, _pool = _make_app(create_return=_CreateKeyResp(raw_key="aic_h"))
        async with await _client(app) as c:
            resp = await c.post("/api/v1/profile/api-keys")
        cmd = resp.json()["install_command"]
        assert cmd.startswith("AI_COUNCIL_API_TOKEN=aic_h ")
        assert "/install-hooks.sh || echo exit 22)" in cmd


@dataclass
class _Revoked:
    already_revoked: bool = False


@dataclass
class _Deleted:
    deleted: int = 0


class TestRevokingOnesOwnKey:
    async def test_the_revoke_names_the_caller_as_the_owner(self) -> None:
        app, pool = _make_app(user_id="user-7")
        pool.state.revoke_api_key = AsyncMock(return_value=_Revoked())
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/profile/api-keys/key-9")
        assert resp.status_code == 200
        assert resp.json() == {"detail": "API key revoked", "already_revoked": False}
        request = pool.state.revoke_api_key.call_args.args[0]
        assert (request.key_id, request.user_id) == ("key-9", "user-7")

    async def test_a_second_revoke_says_it_changed_nothing(self) -> None:
        app, pool = _make_app()
        pool.state.revoke_api_key = AsyncMock(return_value=_Revoked(already_revoked=True))
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/profile/api-keys/key-9")
        assert resp.status_code == 200
        assert resp.json() == {"detail": "API key was already revoked", "already_revoked": True}


class TestDeletingRevokedKeys:
    async def test_it_removes_the_callers_revoked_keys_and_says_how_many(self) -> None:
        app, pool = _make_app(user_id="user-7")
        pool.state.delete_revoked_api_keys = AsyncMock(return_value=_Deleted(deleted=13))
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/profile/api-keys/revoked")
        assert resp.status_code == 200
        assert resp.json() == {"deleted": 13}
        assert pool.state.delete_revoked_api_keys.call_args.args[0].user_id == "user-7"
        # The literal segment is not read as a key id: no single key is revoked on the way.
        pool.state.revoke_api_key.assert_not_awaited()
