"""Tests for the dev-server REST endpoints (T10.4.d).

Coverage: happy path + auth + grpc-error translation for each of:
  POST   /api/v1/tasks/{id}/dev-server   → orchestrator.StartDevServer
  DELETE /api/v1/tasks/{id}/dev-server   → orchestrator.StopDevServer
  GET    /api/v1/tasks/{id}/dev-server   → state.GetDevServer  (no orch hop)

Focused test file (not extending the existing ``test_tasks.py``
``_make_app`` builder) because the dev-server surface is naturally
decoupled from the rest of the workspace task lifecycle — fewer
shared fixtures keep the new tests readable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Test doubles for proto messages
# ---------------------------------------------------------------------------


@dataclass
class _ProtoDevServer:
    task_id: str = "t-1"
    vm_id: str = "vm-1"
    port: int = 30000
    pid: int = 1234
    status: str = "running"
    started_at: int = 1_700_000_000
    updated_at: int = 1_700_000_000
    exit_code: int = 0
    error_message: str = ""
    container_host: str = ""
    entrypoints_json: str = ""


@dataclass
class _GetDevServerResp:
    dev_server: _ProtoDevServer = field(default_factory=_ProtoDevServer)


@dataclass
class _StartDevServerResp:
    # T10.4.followup-e: shared workflow id format ``dev-server-<task_id>``
    # for both Start and Stop (Temporal serialisation primitive).
    workflow_id: str = "dev-server-t-1"


@dataclass
class _StopDevServerResp:
    workflow_id: str = "dev-server-t-1"


# ---------------------------------------------------------------------------
# App builder
# ---------------------------------------------------------------------------


@dataclass
class _ProtoTaskMin:
    """Just enough of betterproto Task for ownership gate to pass."""
    id: str = "t-1"
    user_id: str = "user-1"
    vm_id: str = "vm-1"


@dataclass
class _GetTaskResp:
    task: _ProtoTaskMin = field(default_factory=_ProtoTaskMin)


def _make_app(  # noqa: PLR0913 — keyword-only stub-injection helper
    *,
    get_dev_server_return: _GetDevServerResp | None = None,
    get_dev_server_exc: BaseException | None = None,
    start_dev_server_return: _StartDevServerResp | None = None,
    start_dev_server_exc: BaseException | None = None,
    stop_dev_server_return: _StopDevServerResp | None = None,
    stop_dev_server_exc: BaseException | None = None,
    get_task_return: _GetTaskResp | None = None,
    get_task_exc: BaseException | None = None,
    user_id: str | None = "user-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_dev_server = AsyncMock(
        return_value=get_dev_server_return or _GetDevServerResp(),
        side_effect=get_dev_server_exc,
    )
    # T10.4.followup-d — every owner-gated endpoint hits state.get_task
    # before the actual op.  Default returns a task whose user_id
    # matches the fixture's default user_id so happy-path tests still
    # pass; tests for non-owner behaviour override.
    state.get_task = AsyncMock(
        return_value=get_task_return or _GetTaskResp(),
        side_effect=get_task_exc,
    )
    pool.state = state

    orch = AsyncMock()
    orch.start_dev_server = AsyncMock(
        return_value=start_dev_server_return or _StartDevServerResp(),
        side_effect=start_dev_server_exc,
    )
    orch.stop_dev_server = AsyncMock(
        return_value=stop_dev_server_return or _StopDevServerResp(),
        side_effect=stop_dev_server_exc,
    )
    pool.orchestrator = orch

    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{id}/dev-server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartDevServer:
    async def test_happy_path_returns_202_with_workflow_id(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={
                    "vm_id": "vm-1",
                    "command": "npm run dev",
                    "env": {"NODE_ENV": "development"},
                },
            )
        assert resp.status_code == 202  # noqa: PLR2004
        assert resp.json() == {"workflow_id": "dev-server-t-1"}
        pool.orchestrator.start_dev_server.assert_awaited_once()
        # Verify the proto sent to orchestrator carries all fields.
        proto_req = pool.orchestrator.start_dev_server.await_args.args[0]
        assert proto_req.task_id == "t-1"
        assert proto_req.vm_id == "vm-1"
        assert proto_req.command == "npm run dev"
        assert dict(proto_req.env) == {"NODE_ENV": "development"}

    async def test_unauthenticated_returns_401(self) -> None:
        app, _pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "vm-1", "command": "npm run dev"},
            )
        assert resp.status_code == 401  # noqa: PLR2004

    async def test_already_in_flight_returns_409(self) -> None:
        """Orchestrator ALREADY_EXISTS → 409 so the UI can render
        "Start in flight" without re-triggering."""
        app, _pool = _make_app(
            start_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                "Start already in flight",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "vm-1", "command": "npm run dev"},
            )
        assert resp.status_code == 409  # noqa: PLR2004

    async def test_cross_op_failed_precondition_returns_409(self) -> None:
        """T10.4.followup-e L4: orchestrator surfaces FAILED_PRECONDITION
        for cross-op races (Stop pending while Start arrived).  Gateway
        maps to 409 with the orchestrator's caller-friendly detail so
        the UI can render a "wait for current operation" toast."""
        app, _pool = _make_app(
            start_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "Dev server lifecycle operation in progress for task t-1; "
                "retry after current operation completes",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "vm-1", "command": "npm run dev"},
            )
        assert resp.status_code == 409  # noqa: PLR2004
        assert "in progress" in resp.json()["detail"]

    async def test_missing_command_rejected_at_schema_layer(self) -> None:
        """Pydantic ``min_length=1`` rejects empty command before any
        gRPC call fires — confirms the schema is doing its job."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "vm-1", "command": ""},
            )
        assert resp.status_code == 422  # noqa: PLR2004
        # Schema rejected → no orchestrator call.
        pool.orchestrator.start_dev_server.assert_not_awaited()

    async def test_grpc_invalid_argument_returns_400(self) -> None:
        app, _pool = _make_app(
            start_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "bad vm",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "vm-1", "command": "npm run dev"},
            )
        assert resp.status_code == 400  # noqa: PLR2004

    async def test_empty_vm_id_rejected_at_schema_layer(self) -> None:
        """Pydantic ``min_length=1`` rejects empty vm_id at 422 before
        any gRPC call — pinned so servicer-side `if not vm_id` becomes
        defence-in-depth, not the primary gate."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "", "command": "npm run dev"},
            )
        assert resp.status_code == 422  # noqa: PLR2004
        pool.orchestrator.start_dev_server.assert_not_awaited()


# ---------------------------------------------------------------------------
# DELETE /api/v1/tasks/{id}/dev-server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStopDevServer:
    async def test_happy_path_returns_202_with_workflow_id(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/tasks/t-1/dev-server?vm_id=vm-1",
            )
        assert resp.status_code == 202  # noqa: PLR2004
        assert resp.json() == {"workflow_id": "dev-server-t-1"}
        pool.orchestrator.stop_dev_server.assert_awaited_once()
        proto_req = pool.orchestrator.stop_dev_server.await_args.args[0]
        assert proto_req.task_id == "t-1"
        assert proto_req.vm_id == "vm-1"

    async def test_unauthenticated_returns_401(self) -> None:
        app, _pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/tasks/t-1/dev-server?vm_id=vm-1",
            )
        assert resp.status_code == 401  # noqa: PLR2004

    async def test_missing_vm_id_query_returns_422(self) -> None:
        """``vm_id`` is required query parameter — FastAPI validation
        rejects with 422 if missing."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 422  # noqa: PLR2004
        pool.orchestrator.stop_dev_server.assert_not_awaited()

    async def test_empty_vm_id_query_rejected_at_422(self) -> None:
        """``Query(..., min_length=1)`` rejects empty vm_id at 422
        before reaching the servicer."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t-1/dev-server?vm_id=")
        assert resp.status_code == 422  # noqa: PLR2004
        pool.orchestrator.stop_dev_server.assert_not_awaited()

    async def test_grpc_unavailable_returns_503(self) -> None:
        """Orchestrator UNAVAILABLE → 503.  Symmetric with Start's
        error-translation tests; pinning prevents a future refactor of
        ``_translate_grpc_error`` from accidentally dropping coverage
        for Stop."""
        app, _pool = _make_app(
            stop_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "orchestrator down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/tasks/t-1/dev-server?vm_id=vm-1",
            )
        assert resp.status_code == 503  # noqa: PLR2004

    async def test_grpc_already_exists_returns_409(self) -> None:
        """Duplicate Stop while one is in flight → 409."""
        app, _pool = _make_app(
            stop_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS, "in flight",
            ),
        )
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/tasks/t-1/dev-server?vm_id=vm-1",
            )
        assert resp.status_code == 409  # noqa: PLR2004

    async def test_cross_op_failed_precondition_returns_409(self) -> None:
        """T10.4.followup-e L4: Stop arriving while Start is in its 5s
        bind-verification window — orchestrator pre-flight check
        rejects with FAILED_PRECONDITION → 409 with operator-friendly
        detail."""
        app, _pool = _make_app(
            stop_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "Cannot stop dev server for task t-1: a Start is in "
                "flight (status='starting'); wait for it to complete "
                "or crash",
            ),
        )
        async with await _client(app) as client:
            resp = await client.delete(
                "/api/v1/tasks/t-1/dev-server?vm_id=vm-1",
            )
        assert resp.status_code == 409  # noqa: PLR2004
        assert "Start is in flight" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# GET /api/v1/tasks/{id}/dev-server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetDevServer:
    async def test_happy_path_returns_row_with_preview_url(self) -> None:
        """Verify the state-service row is surfaced + preview_url is
        composed from settings (default ``http://`` + ``preview.localhost``).
        """
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 200  # noqa: PLR2004
        body = resp.json()
        assert body["task_id"] == "t-1"
        assert body["status"] == "running"
        assert body["port"] == 30000  # noqa: PLR2004
        assert body["pid"] == 1234  # noqa: PLR2004
        assert body["preview_url"] == "http://t-1.preview.localhost"
        pool.state.get_dev_server.assert_awaited_once()
        # GET does NOT route through orchestrator — verify.
        pool.orchestrator.start_dev_server.assert_not_awaited()
        pool.orchestrator.stop_dev_server.assert_not_awaited()

    async def test_model_b_entrypoints_parsed_from_json(self) -> None:
        """Model B preview: container_host + the entrypoints JSON blob are
        surfaced as a typed list for the UI service map."""
        row = _ProtoDevServer(
            container_host="172.20.0.5",
            entrypoints_json=(
                '[{"service": "web", "port": 5173, "name": "Web", '
                '"path": "/", "primary": true}, '
                '{"service": "api", "port": 8000, "path": "/health"}]'
            ),
        )
        app, _pool = _make_app(get_dev_server_return=_GetDevServerResp(dev_server=row))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 200  # noqa: PLR2004
        body = resp.json()
        assert body["container_host"] == "172.20.0.5"
        assert [(e["service"], e["port"], e["primary"]) for e in body["entrypoints"]] == [
            ("web", 5173, True), ("api", 8000, False),
        ]

    async def test_host_mode_has_empty_container_fields(self) -> None:
        # Default row (host mode) → empty container_host + entrypoints list.
        app, _pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/dev-server")
        body = resp.json()
        assert body["container_host"] == ""
        assert body["entrypoints"] == []

    async def test_not_registered_synthetic_status_on_404(self) -> None:
        """Missing row → 200 + ``status='not_registered'`` (not 404) so
        the UI gets a consistent shape regardless of whether Start has
        fired."""
        app, _pool = _make_app(
            get_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no row",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 200  # noqa: PLR2004
        body = resp.json()
        assert body["status"] == "not_registered"
        assert body["task_id"] == "t-1"
        assert body["port"] == 0
        assert body["preview_url"] == ""

    async def test_unauthenticated_returns_401(self) -> None:
        app, _pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 401  # noqa: PLR2004

    async def test_state_unavailable_returns_503(self) -> None:
        app, _pool = _make_app(
            get_dev_server_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "state down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 503  # noqa: PLR2004
