"""Tests for ``POST /api/v1/projects/{id}/owner`` — admin-gated ownership
reassignment (M6).

The owner drives background sweeps (analysis + commit-poll under the owner's
per-user forge credentials); an admin uses this endpoint to rescue a project
whose owner was deactivated/deleted. Validation lives in state-service, so the
gateway is a thin proxy: it enforces the admin gate and translates gRPC status
codes to HTTP.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import Project, ReassignProjectOwnerResponse
from api_gateway.routes.projects import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

#: The REAL messages the router consumes. These were hand-written dataclasses "shape-compatible with
#: the betterproto messages"; the ``Project`` one listed only the fields its author knew of, so when
#: the gateway's one projection began reading every field it failed on the first read (the mechanism
#: working — ``knowledge/decision/46b6b5c86586432abd19d99a257a8670``). A real message cannot fall
#: behind the proto.
_ProtoProject = Project
_ReassignResp = ReassignProjectOwnerResponse


def _make_app(
    *,
    reassign_return: _ReassignResp | None = None,
    reassign_exc: BaseException | None = None,
    user_id: str | None = "admin-uuid",
    user_role: str | None = "admin",
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with a mocked grpc_pool + fake auth middleware.

    ``user_role`` other than "admin" (or ``user_id=None`` to skip middleware
    entirely) exercises the ``require_admin`` 403 path.
    """
    app = FastAPI()
    pool = MagicMock()

    mock_state = AsyncMock()
    mock_state.reassign_project_owner = AsyncMock(
        return_value=reassign_return
        or _ReassignResp(project=_ProtoProject(id="p-1", name="demo", owner_id="new")),
        side_effect=reassign_exc,
    )
    pool.state = mock_state
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            if user_role is not None:
                request.state.user_role = user_role
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestAdminGate:
    async def test_non_admin_gets_403_and_no_rpc(self) -> None:
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": "u-2"},
            )
        assert resp.status_code == 403
        pool.state.reassign_project_owner.assert_not_awaited()

    async def test_unauthenticated_gets_403(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": "u-2"},
            )
        assert resp.status_code == 403
        pool.state.reassign_project_owner.assert_not_awaited()


@pytest.mark.asyncio
class TestValidation:
    async def test_missing_new_owner_id_returns_422(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/owner", json={})
        assert resp.status_code == 422

    async def test_empty_new_owner_id_returns_422(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": ""},
            )
        assert resp.status_code == 422


@pytest.mark.asyncio
class TestHappyPath:
    async def test_calls_rpc_with_path_id_and_body_owner(self) -> None:
        app, pool = _make_app(
            reassign_return=_ReassignResp(
                project=_ProtoProject(id="p-1", name="demo", owner_id="u-2"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": "u-2"},
            )
        assert resp.status_code == 200
        pool.state.reassign_project_owner.assert_awaited_once()
        sent = pool.state.reassign_project_owner.await_args.args[0]
        assert sent.project_id == "p-1"
        assert sent.new_owner_id == "u-2"
        assert resp.json()["owner_id"] == "u-2"


@pytest.mark.asyncio
class TestErrorTranslation:
    async def test_unknown_project_returns_404(self) -> None:
        app, _ = _make_app(
            reassign_exc=GRPCError(GRPCStatus.NOT_FOUND, "Project not found: ghost"),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/ghost/owner", json={"new_owner_id": "u-2"},
            )
        assert resp.status_code == 404

    async def test_inactive_or_unknown_owner_returns_400(self) -> None:
        app, _ = _make_app(
            reassign_exc=GRPCError(
                GRPCStatus.INVALID_ARGUMENT, "new owner u-9 not found or inactive",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": "u-9"},
            )
        assert resp.status_code == 400
        assert "not found or inactive" in resp.json()["detail"]

    async def test_unavailable_returns_503(self) -> None:
        app, _ = _make_app(
            reassign_exc=GRPCError(GRPCStatus.UNAVAILABLE, "down"),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": "u-2"},
            )
        assert resp.status_code == 503

    async def test_channel_runtime_error_returns_503(self) -> None:
        app, _ = _make_app(reassign_exc=RuntimeError("no channel"))
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/owner", json={"new_owner_id": "u-2"},
            )
        assert resp.status_code == 503
