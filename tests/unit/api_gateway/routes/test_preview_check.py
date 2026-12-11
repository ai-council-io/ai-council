"""Tests for the preview-URL auth-gate endpoint (T10.3 + followup-a).

Caddy's forward-auth handler hits ``GET /api/v1/auth/preview-check``
before proxying preview-subdomain requests to the dev-server.  The
endpoint runs two gates and returns only a status code (Caddy
short-circuits the proxy on any non-2xx):

  1. **Authentication** — the ``ai_council_access`` cookie must be a
     valid JWT (missing / invalid / expired → 401).
  2. **Per-task ownership** (followup-a) — the caller must own the task
     whose preview they access (task_id = leftmost label of
     ``X-Forwarded-Host``), or be an admin.  Non-owner / unknown task /
     missing host → 403; transient state-service failure → 503
     (fail-closed).

Tests pin every branch + the host-parsing helper.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from ai_council_proto.ai_council.state.v1 import GetTaskRequest
from api_gateway.config import settings
from api_gateway.routes.auth import (
    PREVIEW_ACCESS_COOKIE,
    _extract_task_id_from_host,
    router,
)
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request


def _make_token(
    *,
    sub: str = "u-1",
    email: str = "alice@example.com",
    role: str | None = None,
    token_type: str = "session",
    expires_in: timedelta = timedelta(minutes=10),
    secret: str | None = None,
) -> str:
    """Mint a JWT for tests using the gateway's configured secret +
    algorithm.  Caller can override secret (negative tests), expiry, or
    role (admin-bypass case)."""
    payload: dict[str, object] = {
        "sub": sub,
        "email": email,
        "type": token_type,
        "exp": datetime.now(UTC) + expires_in,
        "iat": datetime.now(UTC),
    }
    if role is not None:
        payload["role"] = role
    if token_type == "vm_agent":
        payload["vm_id"] = "vm-1"
    return jwt.encode(
        payload, secret or settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


class _FakeStateStub:
    """Minimal state-service stub: records GetTask calls and returns a
    task with a configurable owner, or raises a configured GRPCError."""

    def __init__(
        self, *, task_user_id: str = "u-1", exc: Exception | None = None,
    ) -> None:
        self._task_user_id = task_user_id
        self._exc = exc
        self.calls: list[GetTaskRequest] = []

    async def get_task(self, req: GetTaskRequest) -> object:
        self.calls.append(req)
        if self._exc is not None:
            raise self._exc
        return SimpleNamespace(task=SimpleNamespace(user_id=self._task_user_id))


def _make_app(state: _FakeStateStub | None = None) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    # Wire a grpc_pool so ownership lookups resolve; default owner = "u-1".
    app.state.grpc_pool = SimpleNamespace(state=state or _FakeStateStub())
    return app


async def _client(app: FastAPI, cookie: str | None = None) -> AsyncClient:
    """A client carrying the preview cookie — set on the CLIENT, because a per-request
    ``cookies=`` is deprecated in httpx and pyproject.toml makes that warning an error."""
    cookies = {PREVIEW_ACCESS_COOKIE: cookie} if cookie is not None else None
    return AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", cookies=cookies,
    )


_OWNED = {"X-Forwarded-Host": "task-abc.preview.localhost"}


@pytest.mark.asyncio
class TestPreviewCheck:
    async def test_owner_passes_200(self) -> None:
        """Token sub owns the task (task.user_id == sub) → 200, and the
        task_id is taken from the leftmost X-Forwarded-Host label."""
        state = _FakeStateStub(task_user_id="u-1")
        app = _make_app(state)
        token = _make_token(sub="u-1")
        async with await _client(app, token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 200
        assert len(state.calls) == 1
        assert state.calls[0].task_id == "task-abc"

    async def test_non_owner_403(self) -> None:
        """Authenticated but task owned by someone else → 403."""
        state = _FakeStateStub(task_user_id="someone-else")
        app = _make_app(state)
        token = _make_token(sub="u-1")
        async with await _client(app, token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 403

    async def test_admin_bypasses_without_lookup(self) -> None:
        """Admin role → 200 and NO state round-trip (ops affordance)."""
        state = _FakeStateStub(task_user_id="someone-else")
        app = _make_app(state)
        token = _make_token(sub="admin-1", role="admin")
        async with await _client(app, token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 200
        assert state.calls == []  # admin short-circuits before the lookup

    async def test_missing_cookie_returns_401(self) -> None:
        """Caddy forward-auth: non-2xx short-circuits. 401 on missing
        credentials is the canonical denial; no lookup attempted."""
        state = _FakeStateStub()
        app = _make_app(state)
        async with await _client(app) as c:
            resp = await c.get("/api/v1/auth/preview-check")
        assert resp.status_code == 401
        assert state.calls == []

    async def test_invalid_signature_returns_401(self) -> None:
        app = _make_app()
        bad_token = _make_token(secret="not-the-real-secret-but-hs256-length")
        async with await _client(app, bad_token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 401

    async def test_expired_token_returns_401(self) -> None:
        app = _make_app()
        expired = _make_token(expires_in=timedelta(seconds=-10))
        async with await _client(app, expired) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 401

    async def test_garbage_cookie_returns_401(self) -> None:
        """Non-JWT string in cookie slot → 401, not crash."""
        app = _make_app()
        async with await _client(app, "not.a.jwt") as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 401

    async def test_vm_agent_owner_passes(self) -> None:
        """vm_agent tokens carry the owning user in ``sub`` — they pass
        for that user's own tasks (operator debugging a preview)."""
        state = _FakeStateStub(task_user_id="u-1")
        app = _make_app(state)
        vm_token = _make_token(sub="u-1", token_type="vm_agent")
        async with await _client(app, vm_token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 200

    async def test_vm_agent_non_owner_403(self) -> None:
        """A vm_agent token does NOT grant cross-user preview access —
        ownership still applies (followup-a tightens the MVP, which used
        to let any valid JWT through)."""
        state = _FakeStateStub(task_user_id="u-1")
        app = _make_app(state)
        vm_token = _make_token(sub="u-2", token_type="vm_agent")
        async with await _client(app, vm_token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 403

    async def test_task_not_found_returns_403(self) -> None:
        """state NOT_FOUND → 403 (don't disclose task existence)."""
        state = _FakeStateStub(exc=GRPCError(Status.NOT_FOUND))
        app = _make_app(state)
        token = _make_token(sub="u-1")
        async with await _client(app, token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 403

    async def test_state_transport_error_returns_503_fail_closed(self) -> None:
        """Transient state-service failure → 503 (deny). A security gate
        must NOT fall open on an infrastructure blip."""
        state = _FakeStateStub(exc=GRPCError(Status.UNAVAILABLE))
        app = _make_app(state)
        token = _make_token(sub="u-1")
        async with await _client(app, token) as c:
            resp = await c.get("/api/v1/auth/preview-check", headers=_OWNED)
        assert resp.status_code == 503

    async def test_xforwarded_host_preferred_over_host(self) -> None:
        """The task_id comes from X-Forwarded-Host, not the Host header —
        a spoofed Host must not redirect the ownership lookup."""
        state = _FakeStateStub(task_user_id="u-1")
        app = _make_app(state)
        token = _make_token(sub="u-1")
        async with await _client(app, token) as c:
            resp = await c.get(
                "/api/v1/auth/preview-check",
                headers={
                    "X-Forwarded-Host": "real-task.preview.localhost",
                    "Host": "evil.localhost",
                },
            )
        assert resp.status_code == 200
        assert state.calls[0].task_id == "real-task"


def _req(headers: dict[str, str]) -> Request:
    """Build a bare Starlette Request carrying the given headers."""
    scope = {
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    return Request(scope)


class TestExtractTaskIdFromHost:
    def test_empty_when_no_host_headers(self) -> None:
        assert _extract_task_id_from_host(_req({})) == ""

    def test_leftmost_label_from_x_forwarded_host(self) -> None:
        assert _extract_task_id_from_host(
            _req({"x-forwarded-host": "task-abc.preview.example.com"}),
        ) == "task-abc"

    def test_strips_port_suffix(self) -> None:
        assert _extract_task_id_from_host(
            _req({"x-forwarded-host": "t1.preview.localhost:8080"}),
        ) == "t1"

    def test_falls_back_to_host_header(self) -> None:
        assert _extract_task_id_from_host(
            _req({"host": "fallback-task.preview.localhost"}),
        ) == "fallback-task"

    def test_x_forwarded_host_wins_over_host(self) -> None:
        assert _extract_task_id_from_host(
            _req({"x-forwarded-host": "xfh.d.com", "host": "host.d.com"}),
        ) == "xfh"
