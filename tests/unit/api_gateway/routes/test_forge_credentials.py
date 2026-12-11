"""Tests for the per-user forge OAuth-app credential REST surface (M4).

Mirrors ``test_forge_oauth.py``: a bare FastAPI app mounting only this
router, a fake AuthMiddleware that stamps ``request.state.user_id``, and a
monkeypatched permission cache (allow-by-default; the deny test re-patches).
These tests cover the HTTP↔gRPC translation and the security invariants
(never surface the stored ``client_secret``; gate on ``settings:forge_providers``),
not the underlying credential storage (that lives in state-service tests).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.forge.v1 import GetRequestedScopesResponse
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    GetForgeCredentialResponse,
    UpsertForgeCredentialResponse,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS
from api_gateway.authz_cache import permission_cache
from api_gateway.routes.forge_credentials import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions


@pytest.fixture(autouse=True)
def _allow_forge_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-041: credential routes are gated on ``settings:forge_providers``.

    Default every test to ALLOW so the proxy-behaviour tests exercise the
    handler logic; the deny test below re-patches to False.
    """

    # Grant ONLY what these routes are gated on. A blanket allow would
    # silently pass any gate added here later (see authz_stubs).
    stub_permissions(monkeypatch, allow=[("settings", "forge_providers")])


# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


@dataclass
class _Ts:
    seconds: int = 0
    nanos: int = 0


# The real messages, not hand-built look-alikes: a field state-service adds reaches these
# tests the way it reaches the route (ADR-213 added ``auth_method``).
_ForgeCredEntry = ForgeCredentialEntry
_GetForgeCredResp = GetForgeCredentialResponse
_UpsertForgeCredResp = UpsertForgeCredentialResponse


@dataclass
class _DeleteForgeCredResp:
    deleted: bool = False


@dataclass
class _SysCfgResp:
    value: str = ""
    found: bool = False


@dataclass
class _TestConnResp:
    ok: bool = False
    error_message: str = ""


@dataclass
class _DisconnectResp:
    was_connected: bool = False


def _make_app(
    *,
    get_return: _GetForgeCredResp | None = None,
    upsert_return: _UpsertForgeCredResp | None = None,
    delete_return: _DeleteForgeCredResp | None = None,
    sysconfig_return: _SysCfgResp | None = None,
    test_conn_return: _TestConnResp | None = None,
    disconnect_return: _DisconnectResp | None = None,
    get_exc: BaseException | None = None,
    upsert_exc: BaseException | None = None,
    delete_exc: BaseException | None = None,
    sysconfig_exc: BaseException | None = None,
    test_conn_exc: BaseException | None = None,
    disconnect_exc: BaseException | None = None,
    scopes: str = "scopes forge-service asks for",
    user_id: str = "user-1",
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with mocked grpc_pool.state + .forge and fake auth."""
    app = FastAPI()

    pool = MagicMock()

    mock_state = AsyncMock()
    mock_state.get_forge_credential = AsyncMock(
        return_value=get_return or _GetForgeCredResp(),
        side_effect=get_exc,
    )
    mock_state.upsert_forge_credential = AsyncMock(
        return_value=upsert_return or _UpsertForgeCredResp(),
        side_effect=upsert_exc,
    )
    mock_state.delete_forge_credential = AsyncMock(
        return_value=delete_return or _DeleteForgeCredResp(),
        side_effect=delete_exc,
    )
    mock_state.get_system_config = AsyncMock(
        return_value=sysconfig_return or _SysCfgResp(),
        side_effect=sysconfig_exc,
    )
    pool.state = mock_state

    mock_forge = AsyncMock()
    mock_forge.test_provider_connection = AsyncMock(
        return_value=test_conn_return or _TestConnResp(),
        side_effect=test_conn_exc,
    )
    mock_forge.disconnect_forge = AsyncMock(
        return_value=disconnect_return or _DisconnectResp(),
        side_effect=disconnect_exc,
    )
    mock_forge.get_requested_scopes = AsyncMock(
        return_value=GetRequestedScopesResponse(scopes=scopes),
    )
    pool.forge = mock_forge

    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        follow_redirects=False,
    )


# --------------------------------------------------------------------------- #
# GET /{provider}/credentials                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetCredentials:
    async def test_returns_dto_without_client_secret(self) -> None:
        app, pool = _make_app(
            get_return=_GetForgeCredResp(
                found=True,
                entry=_ForgeCredEntry(
                    client_id="pub-client-id",
                    has_secret=True,
                    base_url="https://gitlab.example",
                ),
                client_secret="SUPER-SECRET-SHOULD-NOT-LEAK",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 200
        body = resp.json()
        assert body["configured"] is True
        assert body["client_id"] == "pub-client-id"
        assert body["has_secret"] is True
        assert body["base_url"] == "https://gitlab.example"
        assert body["redirect_uri"].endswith(
            "/api/v1/auth/forge/gitlab/callback",
        )
        # The scopes shown are forge-service's answer for this instance, verbatim: the
        # gateway keeps no copy of what a forge asks for.
        assert body["scopes"] == "scopes forge-service asks for"
        scopes_req = pool.forge.get_requested_scopes.await_args.args[0]
        assert (scopes_req.provider, scopes_req.instance_url) == ("gitlab", "https://gitlab.example")
        # The secret must never cross to the browser — neither the key nor value.
        assert "client_secret" not in body
        assert "SUPER-SECRET-SHOULD-NOT-LEAK" not in resp.text
        # The read is scoped to the caller.
        req = pool.state.get_forge_credential.await_args.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "gitlab"

    async def test_not_configured_returns_empty_shape(self) -> None:
        app, _ = _make_app(get_return=_GetForgeCredResp(found=False))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 200
        body = resp.json()
        assert body["configured"] is False
        assert body["client_id"] == ""
        assert body["has_secret"] is False
        assert body["base_url"] == ""

    async def test_unknown_provider_rejected(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/no-such-forge/credentials")
        assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# PUT /{provider}/credentials                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestPutCredentials:
    async def test_upsert_writes_with_caller_user_id(self) -> None:
        app, pool = _make_app(
            upsert_return=_UpsertForgeCredResp(
                entry=_ForgeCredEntry(
                    client_id="new-id",
                    has_secret=True,
                    base_url="https://gl.example.com",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={
                    "client_id": "new-id",
                    "client_secret": "the-secret",
                    "base_url": "https://gl.example.com",
                },
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "configured": True,
            "client_id": "new-id",
            "has_secret": True,
            "base_url": "https://gl.example.com",
        }
        assert "the-secret" not in resp.text
        req = pool.state.upsert_forge_credential.await_args.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "gitlab"
        assert req.client_id == "new-id"
        assert req.client_secret == "the-secret"

    async def test_empty_client_id_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "", "client_secret": "s"},
            )
        assert resp.status_code == 422
        pool.state.upsert_forge_credential.assert_not_awaited()

    async def test_empty_client_secret_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "id", "client_secret": ""},
            )
        assert resp.status_code == 422
        pool.state.upsert_forge_credential.assert_not_awaited()

    async def test_unknown_provider_400(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/no-such-forge/credentials",
                json={"client_id": "id", "client_secret": "s"},
            )
        assert resp.status_code == 400
        pool.state.upsert_forge_credential.assert_not_awaited()

    async def test_invalid_argument_maps_to_400(self) -> None:
        app, _ = _make_app(upsert_exc=grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "bad provider",
        ))
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "id", "client_secret": "s"},
            )
        assert resp.status_code == 400

    async def test_failed_precondition_maps_to_412(self) -> None:
        app, _ = _make_app(upsert_exc=grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION, "no encryption keys",
        ))
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "id", "client_secret": "s"},
            )
        assert resp.status_code == 412

    async def test_unavailable_maps_to_503(self) -> None:
        app, _ = _make_app(upsert_exc=grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state down",
        ))
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "id", "client_secret": "s"},
            )
        assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# DELETE /{provider}/credentials                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestDeleteCredentials:
    async def test_delete_drops_token_before_credential(self) -> None:
        # Happy path: the token is dropped (disconnect_forge) BEFORE the
        # credential row is deleted. Ordering is load-bearing — disconnect
        # rebuilds the GitLab flow from the per-user creds to revoke the token,
        # so it must run while those creds still exist (otherwise the token is
        # orphaned, un-refreshable and never revoked).
        app, pool = _make_app(delete_return=_DeleteForgeCredResp(deleted=True))
        manager = MagicMock()
        manager.attach_mock(pool.forge.disconnect_forge, "disconnect")
        manager.attach_mock(pool.state.delete_forge_credential, "delete")
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 200
        assert resp.json() == {"deleted": True}
        # disconnect (token drop) runs first, delete (credential row) second.
        assert [c[0] for c in manager.mock_calls] == ["disconnect", "delete"]
        disc_req = pool.forge.disconnect_forge.await_args.args[0]
        assert disc_req.user_id == "user-1"
        assert disc_req.provider == "gitlab"
        del_req = pool.state.delete_forge_credential.await_args.args[0]
        assert del_req.user_id == "user-1"
        assert del_req.provider == "gitlab"

    async def test_disconnect_failure_does_not_fail_delete(self) -> None:
        # forge-service unreachable / user not connected → disconnect_forge
        # errors, but it runs FIRST and its failure must not abort the
        # credential delete (best-effort token cleanup).
        app, pool = _make_app(
            delete_return=_DeleteForgeCredResp(deleted=True),
            disconnect_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "forge unreachable",
            ),
        )
        manager = MagicMock()
        manager.attach_mock(pool.forge.disconnect_forge, "disconnect")
        manager.attach_mock(pool.state.delete_forge_credential, "delete")
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 200
        assert resp.json() == {"deleted": True}
        # disconnect attempted BEFORE delete, and its failure didn't block it.
        assert [c[0] for c in manager.mock_calls] == ["disconnect", "delete"]
        pool.forge.disconnect_forge.assert_awaited_once()
        pool.state.delete_forge_credential.assert_awaited_once()

    async def test_no_row_returns_deleted_false(self) -> None:
        app, _ = _make_app(delete_return=_DeleteForgeCredResp(deleted=False))
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 200
        assert resp.json() == {"deleted": False}

    async def test_unknown_provider_400(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/auth/forge/no-such-forge/credentials")
        assert resp.status_code == 400
        pool.state.delete_forge_credential.assert_not_awaited()

    async def test_state_delete_unavailable_503(self) -> None:
        app, pool = _make_app(delete_exc=grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state down",
        ))
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 503
        # Disconnect runs first (best-effort token drop); the state delete
        # failure then maps to 503.
        pool.forge.disconnect_forge.assert_awaited_once()
        pool.state.delete_forge_credential.assert_awaited_once()


# --------------------------------------------------------------------------- #
# POST /{provider}/credentials/test                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestTestConnection:
    async def test_ok_result(self) -> None:
        app, pool = _make_app(test_conn_return=_TestConnResp(ok=True))
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/gitlab/credentials/test",
            )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "error_message": ""}
        req = pool.forge.test_provider_connection.await_args.args[0]
        assert req.provider == "gitlab"
        assert req.user_id == "user-1"

    async def test_failure_carries_error_message(self) -> None:
        app, _ = _make_app(
            test_conn_return=_TestConnResp(
                ok=False, error_message="credentials rejected (HTTP 401)",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/gitlab/credentials/test",
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "ok": False,
            "error_message": "credentials rejected (HTTP 401)",
        }

    async def test_unknown_provider_400(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/auth/forge/no-such-forge/credentials/test",
            )
        assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# ADR-041 — settings:forge_providers gating                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestForgeProvidersGate:
    async def test_get_denied_without_grant(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/forge/gitlab/credentials")
        assert resp.status_code == 403
        pool.state.get_forge_credential.assert_not_awaited()

    async def test_put_denied_without_grant(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "id", "client_secret": "s"},
            )
        assert resp.status_code == 403
        pool.state.upsert_forge_credential.assert_not_awaited()

    async def test_get_asks_settings_forge_providers_view(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _ = _make_app()
        async with await _client(app) as client:
            await client.get("/api/v1/auth/forge/gitlab/credentials")
        assert calls and calls[0]["resource_type"] == "settings"
        assert calls[0]["feature"] == "forge_providers"
        assert calls[0]["action"] == "view"

    async def test_put_asks_settings_forge_providers_edit(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _ = _make_app(
            upsert_return=_UpsertForgeCredResp(
                entry=_ForgeCredEntry(client_id="id", has_secret=True),
            ),
        )
        async with await _client(app) as client:
            await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "id", "client_secret": "s"},
            )
        assert calls and calls[0]["action"] == "edit"
        assert calls[0]["feature"] == "forge_providers"


@pytest.mark.asyncio
class TestConfiguredMeansComplete:
    """``configured`` reports a COMPLETE row, not merely a present one.

    Before the instance moved onto the row, this flag knew nothing about
    ``base_url`` while ``providers/status`` (which goes through the resolver)
    did — so a user could save an application, see a green badge, and still
    find Connect disabled. The screen contradicted itself.
    """

    async def test_gitlab_row_without_instance_is_not_configured(self) -> None:
        app, _ = _make_app(
            get_return=_GetForgeCredResp(
                found=True,
                entry=_ForgeCredEntry(client_id="cid", has_secret=True, base_url=""),
            ),
        )
        async with await _client(app) as client:
            body = (
                await client.get("/api/v1/auth/forge/gitlab/credentials")
            ).json()
        assert body["configured"] is False
        assert body["base_url"] == ""

    async def test_github_row_needs_no_instance(self) -> None:
        """GitHub's App config is deployment-level — it has no per-user one."""
        app, _ = _make_app(
            get_return=_GetForgeCredResp(
                found=True,
                entry=_ForgeCredEntry(client_id="cid", has_secret=True, base_url=""),
            ),
        )
        async with await _client(app) as client:
            body = (
                await client.get("/api/v1/auth/forge/github/credentials")
            ).json()
        assert body["configured"] is True

    @pytest.mark.parametrize(
        "bad", ["not-a-url", "ftp://gitlab.example", "gitlab.example.com"],
    )
    async def test_rejects_a_base_url_that_is_not_an_http_origin(
        self, bad: str,
    ) -> None:
        """Caught at save time, not at the forge's error page.

        Learning that an instance URL is wrong from the provider's own
        "invalid" screen — after a redirect, in another tab — is the failure
        mode this whole change exists to remove.
        """
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={"client_id": "c", "client_secret": "s", "base_url": bad},
            )
        assert resp.status_code == 422
        # The example address is no forge's: the open gateway offers no forge it may not carry.
        said = " ".join(error["msg"] for error in resp.json()["detail"]).lower()
        assert "e.g. https://" in said, said
        for key in FORGE_PROVIDERS:
            assert key not in said, (key, said)

    async def test_normalises_a_trailing_slash(self) -> None:
        """``<base_url>/oauth/authorize`` must not become a double slash."""
        app, pool = _make_app(
            upsert_return=_UpsertForgeCredResp(entry=_ForgeCredEntry()),
        )
        async with await _client(app) as client:
            await client.put(
                "/api/v1/auth/forge/gitlab/credentials",
                json={
                    "client_id": "c",
                    "client_secret": "s",
                    "base_url": "https://gl.example.com/",
                },
            )
        req = pool.state.upsert_forge_credential.await_args.args[0]
        assert req.base_url == "https://gl.example.com"
