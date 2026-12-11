"""Tests for the task-ownership audit (T10.4.followup-d).

Cross-cutting coverage: every owner-gated endpoint MUST surface 404
when the caller is not the task's owner.  Previously (pre-followup-d)
some endpoints did 403, some did 404, some had no check at all.

Each test follows the same shape:
  1. Build a task owned by a DIFFERENT user than the authenticated
     fixture user (defaults: task.user_id='other', caller='user-1').
  2. Hit the endpoint.
  3. Assert 404 + downstream RPC NOT called.

Step 3 is the security invariant — a missing check would leak data
or trigger a write even though step 2 returned 404, which would be
worse than the symptom.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Minimal protos — just enough fields for ownership-gate flow
# ---------------------------------------------------------------------------


@dataclass
class _ProtoTask:
    id: str = "task-1"
    user_id: str = "user-1"
    vm_id: str = "vm-1"
    project_id: str = "project-1"
    branch: str = "main"
    base_commit: str = ""
    stand_path: str = ""
    status: str = "active"
    backend_config_json: str = "{}"
    created_at: int = 1_700_000_000
    updated_at: int = 1_700_000_000
    name: str = ""
    error_message: str = ""
    mr_provider_id: str = ""
    mr_state: str = ""
    mr_web_url: str = ""
    mr_target_branch: str = ""
    mr_last_polled_at: int = 0


@dataclass
class _GetTaskResp:
    task: _ProtoTask = field(default_factory=_ProtoTask)


# ---------------------------------------------------------------------------
# Builder — produces an app whose state.get_task returns a task owned
# by ``owner`` (default "other-user" → non-owner path).
# ---------------------------------------------------------------------------


def _make_app(
    *, owner: str = "other-user",
    caller: str = "user-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_task = AsyncMock(
        return_value=_GetTaskResp(task=_ProtoTask(user_id=owner)),
    )
    # Wire every downstream service stub as AsyncMock so we can assert
    # "not called" after a 404.  Test failures with "AssertionError:
    # Expected X to not have been awaited" mean the ownership gate
    # didn't fire — exactly the bug we're guarding against.
    state.update_task = AsyncMock()
    state.delete_task = AsyncMock()
    state.get_dev_server = AsyncMock()
    pool.state = state

    orch = AsyncMock()
    orch.abandon_task = AsyncMock()
    orch.start_dev_server = AsyncMock()
    orch.stop_dev_server = AsyncMock()
    pool.orchestrator = orch

    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = caller
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# Per-endpoint non-owner tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestNonOwnerGets404:
    """Each test pins a specific endpoint's ownership gate.  Status
    is 404 (existence-hiding); downstream RPC asserted not called."""

    async def test_get_task(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/tasks/t-1")
        assert resp.status_code == 404
        # get_task IS called (by the ownership helper itself), but
        # nothing else fires.
        pool.state.update_task.assert_not_awaited()

    async def test_rename_task(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.patch(
                "/api/v1/tasks/t-1/name", json={"name": "renamed"},
            )
        assert resp.status_code == 404
        pool.state.update_task.assert_not_awaited()

    async def test_abandon_task(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post("/api/v1/tasks/t-1/abandon")
        assert resp.status_code == 404
        pool.orchestrator.abandon_task.assert_not_awaited()

    async def test_start_dev_server(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/tasks/t-1/dev-server",
                json={"vm_id": "vm-1", "command": "npm run dev"},
            )
        assert resp.status_code == 404
        pool.orchestrator.start_dev_server.assert_not_awaited()

    async def test_stop_dev_server(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.delete(
                "/api/v1/tasks/t-1/dev-server?vm_id=vm-1",
            )
        assert resp.status_code == 404
        pool.orchestrator.stop_dev_server.assert_not_awaited()

    async def test_get_dev_server(self) -> None:
        """Even with the 'not_registered' synthetic shape, non-owners
        must see 404 — the ownership gate fires BEFORE the dev_server
        lookup, so the synthetic payload can never leak task existence."""
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/tasks/t-1/dev-server")
        assert resp.status_code == 404
        pool.state.get_dev_server.assert_not_awaited()

    async def test_submit_message(self) -> None:
        """Submitting a chat message to someone else's task would
        trigger a workflow signal against their runner."""
        app, pool = _make_app()
        # Wire submit_user_prompt as AsyncMock so we can assert not awaited.
        pool.orchestrator.submit_user_prompt = AsyncMock()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/tasks/t-1/submit-message",
                json={"content": "hello", "attachments": []},
            )
        assert resp.status_code == 404
        pool.orchestrator.submit_user_prompt.assert_not_awaited()

    async def test_list_task_messages(self) -> None:
        """Reading chat history is read-only but still owner-gated —
        chat content can be sensitive (commands, secrets pasted in)."""
        app, pool = _make_app()
        pool.state.list_chat_messages = AsyncMock()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/tasks/t-1/messages?limit=20")
        assert resp.status_code == 404
        pool.state.list_chat_messages.assert_not_awaited()


@pytest.mark.asyncio
class TestOwnerGets200:
    """Pin happy paths through the same fixture — caller == owner.
    These tests would fail if the helper rejected matching users."""

    async def test_get_task_owner(self) -> None:
        app, _ = _make_app(owner="user-1", caller="user-1")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/tasks/t-1")
        assert resp.status_code == 200

    async def test_abandon_task_owner(self) -> None:
        """Owner-positive control for abandon; downstream orchestrator
        gets called.  Default AsyncMock return is fine — we just check
        the gate let us through."""
        app, pool = _make_app(owner="user-1", caller="user-1")
        # AsyncMock returns a MagicMock for .workflow_id by default,
        # which serialises via FastAPI fine for this smoke check.
        pool.orchestrator.abandon_task.return_value = MagicMock(
            workflow_id="task-lifecycle-t-1",
        )
        async with await _client(app) as c:
            resp = await c.post("/api/v1/tasks/t-1/abandon")
        assert resp.status_code == 200
        pool.orchestrator.abandon_task.assert_awaited_once()


@pytest.mark.asyncio
class TestMissingTaskAlsoGets404:
    """Helper must treat NOT_FOUND from state.get_task identically to
    'task is owned by someone else' — same 404, same existence-hiding."""

    async def test_state_not_found_yields_404(self) -> None:
        import grpclib
        app = FastAPI()
        pool = MagicMock()
        state = AsyncMock()
        state.get_task = AsyncMock(
            side_effect=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no such task",
            ),
        )
        state.update_task = AsyncMock()
        pool.state = state
        pool.record_success = MagicMock()
        pool.record_failure = MagicMock()
        app.state.grpc_pool = pool

        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = "user-1"
            return await call_next(request)
        app.include_router(router)
        async with await _client(app) as c:
            resp = await c.get("/api/v1/tasks/t-1")
        assert resp.status_code == 404
        pool.state.update_task.assert_not_awaited()


@pytest.mark.asyncio
class TestUnauthenticatedGets401:
    """Auth gate fires before ownership gate — no get_task even."""

    async def test_get_task_unauth(self) -> None:
        app = FastAPI()
        pool = MagicMock()
        state = AsyncMock()
        state.get_task = AsyncMock()
        pool.state = state
        pool.record_success = MagicMock()
        pool.record_failure = MagicMock()
        app.state.grpc_pool = pool

        @app.middleware("http")
        async def _no_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            return await call_next(request)
        app.include_router(router)
        async with await _client(app) as c:
            resp = await c.get("/api/v1/tasks/t-1")
        assert resp.status_code == 401
        # State NEVER called — auth gate is first.
        pool.state.get_task.assert_not_awaited()
