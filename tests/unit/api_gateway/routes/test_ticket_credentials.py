"""Tests for the per-user Redmine ticketing credential REST surface (ADR-056).

Mirrors ``test_google_credentials``: a FastAPI app built with the prod
``GLOBAL_DEPENDENCIES`` mounting only this router, fake auth stamping
``request.state.user_id``, and a monkeypatched permission cache. Covers
HTTP<->gRPC translation + the security invariants (never surface ``api_key``;
gate on ``settings:ticket_sources``; single-hop delete — no OAuth token to
revoke).
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeleteTicketCredentialResponse as _DeleteResp,
)
from ai_council_proto.ai_council.state.v1 import (
    GetTicketCredentialResponse as _GetResp,
)
from ai_council_proto.ai_council.state.v1 import (
    TicketCredentialEntry as _CredEntry,
)
from ai_council_proto.ai_council.state.v1 import (
    UpsertTicketCredentialResponse as _UpsertResp,
)
from ai_council_proto.ai_council.ticketing.v1 import (
    TestConnectionResponse as _TestConnResp,
)
from ai_council_proto.ai_council.ticketing.v1 import (
    TicketSourceStatus as _Status,
)
from api_gateway.authz_cache import permission_cache
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.ticket_credentials import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

_BASE = "/api/v1/auth/ticketing/redmine/credentials"
_JIRA = "/api/v1/auth/ticketing/jira/credentials"


@pytest.fixture(autouse=True)
def _allow(monkeypatch: pytest.MonkeyPatch) -> None:
    # Grant ONLY what these routes are gated on. A blanket allow would
    # silently pass any gate added here later (see authz_stubs).
    stub_permissions(monkeypatch, allow=[("settings", "ticket_sources")])


def _make_app(
    *,
    get_return: _GetResp | None = None,
    upsert_return: _UpsertResp | None = None,
    delete_return: _DeleteResp | None = None,
    test_conn_return: _TestConnResp | None = None,
    get_exc: BaseException | None = None,
    upsert_exc: BaseException | None = None,
    delete_exc: BaseException | None = None,
    test_conn_exc: BaseException | None = None,
    user_id: str = "user-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()

    state = AsyncMock()
    state.get_ticket_credential = AsyncMock(
        return_value=get_return or _GetResp(), side_effect=get_exc,
    )
    state.upsert_ticket_credential = AsyncMock(
        return_value=upsert_return or _UpsertResp(), side_effect=upsert_exc,
    )
    state.delete_ticket_credential = AsyncMock(
        return_value=delete_return or _DeleteResp(), side_effect=delete_exc,
    )
    pool.state = state

    ticketing = AsyncMock()
    ticketing.test_connection = AsyncMock(
        return_value=test_conn_return or _TestConnResp(), side_effect=test_conn_exc,
    )
    pool.ticketing = ticketing

    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", follow_redirects=False,
    )


@pytest.mark.asyncio
class TestGet:
    async def test_returns_dto_without_api_key(self) -> None:
        app, pool = _make_app(
            get_return=_GetResp(
                found=True,
                entry=_CredEntry(base_url="https://redmine.example", has_key=True),
                api_key="SHOULD-NOT-LEAK",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(_BASE)
        assert resp.status_code == 200
        body = resp.json()
        assert body["configured"] is True
        assert body["base_url"] == "https://redmine.example"
        assert body["has_key"] is True
        assert "api_key" not in body
        assert "SHOULD-NOT-LEAK" not in resp.text
        req = pool.state.get_ticket_credential.await_args.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "redmine"

    async def test_not_configured(self) -> None:
        app, _ = _make_app(get_return=_GetResp(found=False))
        async with await _client(app) as client:
            resp = await client.get(_BASE)
        body = resp.json()
        assert body["configured"] is False
        assert body["has_key"] is False

    async def test_unknown_provider_400(self) -> None:
        # YouTrack: a real tracker Council does not read.
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/ticketing/youtrack/credentials")
        assert resp.status_code == 400
        pool.state.get_ticket_credential.assert_not_awaited()

    async def test_the_account_beside_the_secret_reaches_the_page(self) -> None:
        # Jira Cloud signs in with the account's email and an API token; the page shows the
        # email it was saved with (it is no secret), never the token.
        app, _ = _make_app(
            get_return=_GetResp(
                found=True,
                entry=_CredEntry(
                    base_url="https://acme.atlassian.net", account="dev@acme.example",
                    has_key=True,
                ),
                api_key="SHOULD-NOT-LEAK",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(_JIRA)
        assert resp.status_code == 200
        assert resp.json() == {
            "configured": True, "base_url": "https://acme.atlassian.net",
            "account": "dev@acme.example", "has_key": True,
        }
        assert "SHOULD-NOT-LEAK" not in resp.text


@pytest.mark.asyncio
class TestPut:
    async def test_upsert_writes_with_caller_user_id(self) -> None:
        app, pool = _make_app(
            upsert_return=_UpsertResp(entry=_CredEntry(base_url="https://r.example", has_key=True)),
        )
        async with await _client(app) as client:
            resp = await client.put(
                _BASE, json={"base_url": "https://r.example", "api_key": "SHOULD-NOT-LEAK"},
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "configured": True, "base_url": "https://r.example", "account": "", "has_key": True,
        }
        assert "SHOULD-NOT-LEAK" not in resp.text
        req = pool.state.upsert_ticket_credential.await_args.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "redmine"
        assert req.api_key == "SHOULD-NOT-LEAK"
        assert req.account == ""

    async def test_the_account_is_saved_with_the_secret(self) -> None:
        app, pool = _make_app(
            upsert_return=_UpsertResp(entry=_CredEntry(
                base_url="https://acme.atlassian.net", account="dev@acme.example", has_key=True,
            )),
        )
        async with await _client(app) as client:
            resp = await client.put(_JIRA, json={
                "base_url": "https://acme.atlassian.net", "account": "dev@acme.example",
                "api_key": "ATATT-token",
            })
        assert resp.status_code == 200
        assert resp.json() == {
            "configured": True, "base_url": "https://acme.atlassian.net",
            "account": "dev@acme.example", "has_key": True,
        }
        req = pool.state.upsert_ticket_credential.await_args.args[0]
        assert (req.provider, req.account, req.api_key) == (
            "jira", "dev@acme.example", "ATATT-token",
        )

    async def test_empty_fields_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.put(_BASE, json={"base_url": "", "api_key": "k"})
        assert resp.status_code == 422
        pool.state.upsert_ticket_credential.assert_not_awaited()

    async def test_failed_precondition_412(self) -> None:
        app, _ = _make_app(upsert_exc=grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION, "no keys",
        ))
        async with await _client(app) as client:
            resp = await client.put(_BASE, json={"base_url": "https://r", "api_key": "k"})
        assert resp.status_code == 412


@pytest.mark.asyncio
class TestDelete:
    async def test_single_hop_delete(self) -> None:
        app, pool = _make_app(delete_return=_DeleteResp(deleted=True))
        async with await _client(app) as client:
            resp = await client.delete(_BASE)
        assert resp.status_code == 200
        assert resp.json() == {"deleted": True}
        pool.state.delete_ticket_credential.assert_awaited_once()
        req = pool.state.delete_ticket_credential.await_args.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "redmine"


@pytest.mark.asyncio
class TestTestConnection:
    async def test_ok(self) -> None:
        app, pool = _make_app(
            test_conn_return=_TestConnResp(status=_Status(status="OK", operational=True)),
        )
        async with await _client(app) as client:
            resp = await client.post(f"{_BASE}/test")
        assert resp.status_code == 200
        assert resp.json() == {"status": "OK", "operational": True, "message": ""}
        req = pool.ticketing.test_connection.await_args.args[0]
        assert req.user_id == "user-1"
        assert req.provider == "redmine"

    async def test_broken_carries_message(self) -> None:
        app, _ = _make_app(
            test_conn_return=_TestConnResp(
                status=_Status(status="UNAUTHORIZED", operational=False, message="bad key"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(f"{_BASE}/test")
        assert resp.json() == {
            "status": "UNAUTHORIZED", "operational": False, "message": "bad key",
        }


@pytest.mark.asyncio
class TestGate:
    async def test_get_denied_without_grant(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(_BASE)
        assert resp.status_code == 403
        pool.state.get_ticket_credential.assert_not_awaited()

    async def test_get_asks_ticket_sources_view(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _ = _make_app()
        async with await _client(app) as client:
            await client.get(_BASE)
        assert calls and calls[0]["resource_type"] == "settings"
        assert calls[0]["feature"] == "ticket_sources"
        assert calls[0]["action"] == "view"


@pytest.mark.asyncio
class TestProviders:
    """``GET /providers`` passes on the trackers the build reads, in the server's order."""

    async def test_passes_the_servers_list_on(self) -> None:
        from ai_council_proto.ai_council.ticketing.v1 import ListProvidersResponse

        app, pool = _make_app()
        # An order the shared list does not have, so a route that re-sorted or substituted
        # the shared list would answer differently.
        pool.ticketing.list_providers = AsyncMock(
            return_value=ListProvidersResponse(providers=["jira", "github"]),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/ticketing/providers")
        assert resp.status_code == 200
        assert resp.json() == {"providers": ["jira", "github"]}

    async def test_an_unreachable_service_is_ours_not_an_empty_list(self) -> None:
        app, pool = _make_app()
        pool.ticketing.list_providers = AsyncMock(
            side_effect=grpclib.GRPCError(grpclib.Status.UNAVAILABLE, "ticketing-service down"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/auth/ticketing/providers")
        assert resp.status_code == 503
        assert "ticketing-service down" in resp.json()["detail"]

    async def test_asks_ticket_sources_view(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ai_council_proto.ai_council.ticketing.v1 import ListProvidersResponse

        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, pool = _make_app()
        pool.ticketing.list_providers = AsyncMock(return_value=ListProvidersResponse())
        async with await _client(app) as client:
            await client.get("/api/v1/auth/ticketing/providers")
        assert [(c["resource_type"], c["feature"], c["action"]) for c in calls] == [
            ("settings", "ticket_sources", "view"),
        ]
