"""Tests for admin ``system_config`` REST endpoints (T1.11.c.i, ADR-024)."""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from api_gateway.routes.system_config import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


@dataclass
class _ProtoEntry:
    key: str = ""
    updated_at_seconds: int = 0
    updated_by: str = ""
    # Plaintext for non-secret keys; empty string is what state-service sends
    # for a secret (and for anything it has not classified).
    value: str = ""


@dataclass
class _GetResp:
    value: str = ""
    found: bool = False
    entry: _ProtoEntry = field(default_factory=_ProtoEntry)


@dataclass
class _SetResp:
    entry: _ProtoEntry = field(default_factory=_ProtoEntry)


@dataclass
class _DeleteResp:
    deleted: bool = False


@dataclass
class _ListResp:
    entries: list[_ProtoEntry] = field(default_factory=list)


def _entry(
    key: str,
    ts: int = 1735_000_000,
    by: str = "admin-uuid",
    value: str = "",
) -> _ProtoEntry:
    """Match servicer wire-format: ``updated_at`` is a Timestamp message
    on the proto side; tests use a stand-in object exposing
    ``.seconds`` so the route can convert to ISO with the same code path
    as ``users.py``."""
    e = _ProtoEntry(key=key, updated_by=by, value=value)
    # Mimic Timestamp shape — ``.seconds`` is what _ts_to_iso reads.
    e.updated_at = MagicMock()  # type: ignore[attr-defined]
    e.updated_at.seconds = ts  # type: ignore[attr-defined]
    return e


def _make_app(
    *,
    list_return: _ListResp | None = None,
    set_return: _SetResp | None = None,
    delete_return: _DeleteResp | None = None,
    list_exc: BaseException | None = None,
    set_exc: BaseException | None = None,
    delete_exc: BaseException | None = None,
    user_id: str | None = "admin-uuid",
    user_role: str | None = "admin",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    mock_state = AsyncMock()
    mock_state.list_system_config_keys = AsyncMock(
        return_value=list_return or _ListResp(),
        side_effect=list_exc,
    )
    mock_state.set_system_config = AsyncMock(
        return_value=set_return or _SetResp(),
        side_effect=set_exc,
    )
    mock_state.delete_system_config = AsyncMock(
        return_value=delete_return or _DeleteResp(),
        side_effect=delete_exc,
    )
    pool.state = mock_state
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            request.state.user_role = user_role
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# --------------------------------------------------------------------------- #
# Auth gate                                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestAdminGate:
    async def test_non_admin_user_gets_403(self) -> None:
        app, _ = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/admin/system-config")
            assert resp.status_code == 403

    async def test_unauthenticated_user_gets_403(self) -> None:
        """Auth middleware fake omits user_role → require_admin defaults
        to ``user`` and rejects."""
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/admin/system-config")
            assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# GET /admin/system-config                                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListSystemConfig:
    async def test_forwards_value_only_where_state_service_sent_one(self) -> None:
        """The gateway does not classify — it forwards.

        state-service decides what is a secret (NON_SECRET_SYSTEM_CONFIG_KEYS)
        and sends an empty string for everything else; keeping that decision
        in one place is why this route must not re-implement it. An empty
        proto string becomes ``None`` so the UI can tell "nothing to show"
        from "the stored value is an empty string".
        """
        list_resp = _ListResp(entries=[
            _entry("forge.github.app_private_key_pem"),
            _entry("forge.github.app_id", by="admin-2", value="5107032"),
        ])
        app, _ = _make_app(list_return=list_resp)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/admin/system-config")
            assert resp.status_code == 200
            entries = resp.json()["entries"]
            assert [e["key"] for e in entries] == [
                "forge.github.app_private_key_pem", "forge.github.app_id",
            ]
            # Secret: no plaintext, ever.
            assert entries[0]["value"] is None
            # Non-secret: forwarded verbatim.
            assert entries[1]["value"] == "5107032"
            assert entries[0]["updated_by"] == "admin-uuid"
            assert entries[0]["updated_at"] is not None

    async def test_empty_list(self) -> None:
        app, _ = _make_app(list_return=_ListResp(entries=[]))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/admin/system-config")
            assert resp.status_code == 200
            assert resp.json() == {"entries": []}

    async def test_state_unavailable_503(self) -> None:
        app, _ = _make_app(list_exc=grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state down",
        ))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/admin/system-config")
            assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# PUT /admin/system-config/{key}                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestSetSystemConfig:
    async def test_happy_path(self) -> None:
        set_resp = _SetResp(entry=_entry("forge.gitlab.base_url"))
        app, pool = _make_app(set_return=set_resp)
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/forge.gitlab.base_url",
                json={"value": "https://gl.example.com"},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["key"] == "forge.gitlab.base_url"
            # The write ECHO stays valueless regardless of classification —
            # the caller just sent the value, echoing it back buys nothing.
            assert body["value"] is None
            # Stub got the right payload — including admin_uuid stamped from auth.
            kwargs = pool.state.set_system_config.await_args.args[0]
            assert kwargs.key == "forge.gitlab.base_url"
            assert kwargs.value == "https://gl.example.com"
            assert kwargs.actor_id == "admin-uuid"

    async def test_unsupported_key_400(self) -> None:
        app, _ = _make_app(set_exc=grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "unsupported key",
        ))
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/totally.bogus.key",
                json={"value": "x"},
            )
            assert resp.status_code == 400

    async def test_empty_value_422(self) -> None:
        """Pydantic rejects min_length=1 violation with 422 before the
        request reaches the gRPC layer."""
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
                json={"value": ""},
            )
            assert resp.status_code == 422

    async def test_oversized_value_422(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
                json={"value": "x" * (16 * 1024 + 1)},
            )
            assert resp.status_code == 422

    async def test_failed_precondition_412(self) -> None:
        """state-service has no encryption keys configured → operator
        misconfig → 412 Precondition Failed (mirrors how forge_oauth.py
        maps ``FAILED_PRECONDITION``)."""
        app, _ = _make_app(set_exc=grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "encryption keys not configured",
        ))
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
                json={"value": "x"},
            )
            assert resp.status_code == 412

    async def test_state_unavailable_503(self) -> None:
        app, _ = _make_app(set_exc=grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "down",
        ))
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
                json={"value": "x"},
            )
            assert resp.status_code == 503

    async def test_non_admin_blocked(self) -> None:
        """Defence in depth: even with valid body, non-admin gets 403
        before the gRPC layer is touched."""
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.put(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
                json={"value": "x"},
            )
            assert resp.status_code == 403
            pool.state.set_system_config.assert_not_awaited()


# --------------------------------------------------------------------------- #
# DELETE /admin/system-config/{key}                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestDeleteSystemConfig:
    async def test_happy_path_returns_deleted_true(self) -> None:
        app, pool = _make_app(delete_return=_DeleteResp(deleted=True))
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["deleted"] is True
            kwargs = pool.state.delete_system_config.await_args.args[0]
            assert kwargs.key == "forge.gitlab.client_id"
            assert kwargs.actor_id == "admin-uuid"

    async def test_no_row_returns_deleted_false(self) -> None:
        app, _ = _make_app(delete_return=_DeleteResp(deleted=False))
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
            )
            assert resp.status_code == 200
            assert resp.json() == {"deleted": False}

    async def test_unsupported_key_400(self) -> None:
        app, _ = _make_app(delete_exc=grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "unsupported key",
        ))
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/admin/system-config/totally.bogus.key",
            )
            assert resp.status_code == 400

    async def test_non_admin_blocked(self) -> None:
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/admin/system-config/forge.gitlab.client_id",
            )
            assert resp.status_code == 403
            pool.state.delete_system_config.assert_not_awaited()
