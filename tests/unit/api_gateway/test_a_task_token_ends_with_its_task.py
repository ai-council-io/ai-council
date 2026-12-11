"""A task token works only while its task is open (RN-3.1, RN-D20).

agent-gateway mints the token for a task's OWNER when an agent starts that task's claude; one
claude serves every turn of the task, so the token is long-lived by design and its clock is not
what ends it. The api-gateway asks state-service for the task on each request the token makes
and refuses it once the task is finished, gone, or unknowable — the last one as 503, so an
outage is not read as a revoked credential.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import GetTaskResponse, Task
from ai_council_shared.auth import TokenSubject, mint_session_token, mint_task_token
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.middleware.auth import AuthMiddleware
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

_SECRET = "test-secret-key-for-unit-tests-32bytes!"


def _task(status: str) -> AsyncMock:
    return AsyncMock(return_value=GetTaskResponse(task=Task(id="task-1", user_id="user-b", status=status)))


def _app(get_task: AsyncMock) -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/echo")
    async def echo(request: Request) -> dict:
        return {"user_id": request.state.user_id, "company_id": request.state.company_id}

    pool = MagicMock()
    pool.state.get_task = get_task
    app.state.grpc_pool = pool
    return app


@pytest.fixture(autouse=True)
def _settings():
    with patch("api_gateway.middleware.auth.settings") as mock:
        mock.jwt_secret = _SECRET
        mock.jwt_algorithm = "HS256"
        yield mock


def _task_token() -> str:
    subject = TokenSubject(user_id="user-b", email="b@example.test", company_id="company-1")
    return mint_task_token(subject, _SECRET, task_id="task-1", ttl_seconds=3600)


async def _get(app: FastAPI, token: str) -> tuple[int, dict]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/echo", headers={"Authorization": f"Bearer {token}"})
    return response.status_code, response.json()


@pytest.mark.asyncio
async def test_an_open_task_s_token_acts_as_its_owner() -> None:
    get_task = _task("active")

    status, body = await _get(_app(get_task), _task_token())

    assert (status, body) == (200, {"user_id": "user-b", "company_id": "company-1"})
    get_task.assert_awaited_once()
    asked = get_task.await_args
    assert asked is not None
    assert asked.args[0].task_id == "task-1"


@pytest.mark.parametrize("finished", ["completed", "abandoned", "archived", "deleted"])
@pytest.mark.asyncio
async def test_a_finished_task_s_token_is_refused(finished: str) -> None:
    status, body = await _get(_app(_task(finished)), _task_token())

    assert status == 401
    assert finished in body["detail"]


@pytest.mark.asyncio
async def test_a_task_that_no_longer_exists_ends_its_token() -> None:
    gone = AsyncMock(side_effect=GRPCError(GRPCStatus.NOT_FOUND, "no task"))

    status, body = await _get(_app(gone), _task_token())

    assert status == 401
    assert "task-1" in body["detail"]


@pytest.mark.parametrize(
    "outage",
    [UpstreamUnavailableError("state", "get_task"), GRPCError(GRPCStatus.UNAVAILABLE, "down")],
)
@pytest.mark.asyncio
async def test_a_task_nobody_could_look_up_is_an_outage_not_a_revocation(outage: Exception) -> None:
    status, _ = await _get(_app(AsyncMock(side_effect=outage)), _task_token())

    assert status == 503


@pytest.mark.asyncio
async def test_control_a_login_token_names_no_task_and_costs_no_lookup() -> None:
    get_task = _task("completed")

    status, _ = await _get(_app(get_task), mint_session_token("user-b", _SECRET, company_id="company-1"))

    assert status == 200
    get_task.assert_not_awaited()
