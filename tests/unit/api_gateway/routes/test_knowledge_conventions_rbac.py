"""RBAC gating wiring for the conventions / knowledge routers (ADR-041, phase 3.2.b).

These two routers mix reads and writes in a single module, so — unlike the
single-action routers gated at the ``include_router`` level in ``main.py`` — they
gate **per route**: reads require ``<feature>:view``, writes require
``<feature>:edit``. Gating per route (instead of the whole router at ``view``)
keeps the actions independent, so a role granted only ``edit`` can still write.

This test pins that wiring: it denies at the permission layer and asserts the
``(resource_type, feature, action, scope_id)`` the gate passed for each route.
A deny short-circuits inside the gate, before the handler runs, so no downstream
graph/rag mocks are needed. The lattice / owner / admin / cross-company branches
themselves live in ``test_dependencies`` (phase 3.1); here we only pin the per-route
action mapping.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.authz_cache import permission_cache
from api_gateway.routes import conventions, knowledge
from fastapi import APIRouter, FastAPI, Request
from httpx import ASGITransport, AsyncClient


@dataclass
class _Project:
    id: str = "p1"
    owner_id: str = "owner-x"  # never the caller → owner bypass off
    company_id: str = "co-1"  # same as the caller → cross-company 404 off


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _make_app(router: APIRouter, *, role: str = "user") -> FastAPI:
    app = FastAPI()
    pool = MagicMock()
    pool.state.get_project = AsyncMock(return_value=_GetProjectResp())
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app


@pytest.fixture
def deny_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Force every permission check to DENY and record its kwargs."""
    calls: list[dict[str, Any]] = []

    async def _deny(_pool: object, **kwargs: Any) -> bool:
        calls.append(kwargs)
        return False

    monkeypatch.setattr(permission_cache, "check", _deny)
    return calls


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# (router, method, path, feature, expected_action) — body-less routes only, so
# the deny fires before any request-body validation could intervene.
_CASES = [
    # conventions — reads → view
    (conventions.router, "GET", "/api/v1/projects/p1/conventions", "conventions", "view"),
    (conventions.router, "GET", "/api/v1/projects/p1/conventions/some-fqn", "conventions", "view"),
    (conventions.router, "GET", "/api/v1/projects/p1/conventions/project-scope", "conventions", "view"),
    (conventions.router, "GET", "/api/v1/projects/p1/context-for-path", "conventions", "view"),
    # conventions — writes → edit
    (conventions.router, "DELETE", "/api/v1/projects/p1/conventions/some-fqn", "conventions", "edit"),
    (conventions.router, "POST", "/api/v1/projects/p1/conventions/rebind", "conventions", "edit"),
    (conventions.router, "POST", "/api/v1/projects/p1/conventions/some-fqn/approve", "conventions", "edit"),
    # knowledge — reads → view
    (knowledge.router, "GET", "/api/v1/projects/p1/knowledge", "knowledge", "view"),
    (knowledge.router, "GET", "/api/v1/projects/p1/knowledge/some-fqn", "knowledge", "view"),
    # knowledge — writes → edit
    (knowledge.router, "DELETE", "/api/v1/projects/p1/knowledge/some-fqn", "knowledge", "edit"),
    (knowledge.router, "POST", "/api/v1/projects/p1/knowledge/some-fqn/restore", "knowledge", "edit"),
    (knowledge.router, "POST", "/api/v1/projects/p1/knowledge/some-fqn/approve", "knowledge", "edit"),
    (knowledge.router, "DELETE", "/api/v1/projects/p1/drafts", "knowledge", "edit"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("router", "method", "path", "feature", "action"), _CASES)
async def test_route_gate_uses_expected_action(
    deny_calls: list[dict[str, Any]],
    router: APIRouter,
    method: str,
    path: str,
    feature: str,
    action: str,
) -> None:
    app = _make_app(router)
    async with await _client(app) as c:
        resp = await c.request(method, path)

    # Permission denied → 403 (existence already confirmed: same company).
    assert resp.status_code == 403, (method, path, resp.text)
    assert len(deny_calls) == 1
    kw = deny_calls[0]
    assert kw["resource_type"] == "project_feature"
    assert kw["feature"] == feature
    assert kw["action"] == action
    assert kw["scope_id"] == "p1"
    assert kw["is_platform_admin"] is False


@pytest.mark.asyncio
async def test_platform_admin_bypasses_gate_on_write(
    deny_calls: list[dict[str, Any]],
) -> None:
    """A platform admin is allowed by ``permission_cache.check`` itself
    (is_platform_admin short-circuit), so the deny recorder still gets the
    call but the real cache would return True. Here we assert the admin flag
    is propagated so the bypass can take effect."""
    app = _make_app(conventions.router, role="admin")
    async with await _client(app) as c:
        resp = await c.post("/api/v1/projects/p1/conventions/rebind")
    # Our recorder denies unconditionally, so we get 403, but the gate must
    # have passed is_platform_admin=True (the real cache bypasses on that).
    assert resp.status_code == 403
    assert deny_calls[0]["is_platform_admin"] is True
    assert deny_calls[0]["action"] == "edit"
