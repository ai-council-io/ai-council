"""System health, «Check now»: one connection check through the host worker's claude (RN-1.0).

`POST /api/v1/admin/system-health/connection-check` is a thin proxy to the orchestrator's
`CheckClaudeConnection`, which waits for the check inline. Pinned here: every field the RPC returns
reaches the page (the response model is a filter), the transport deadline derives from the shared
budget, a check that could not run answers 503 with the orchestrator's own sentence, and the caller
is carried for the audit line.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import CheckClaudeConnectionResponse
from ai_council_shared.agent_budgets import CONNECTION_CHECK_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import system_health
from api_gateway.schemas.system_health import ConnectionCheckResponse
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from grpclib.exceptions import GRPCError

_PATH = "/api/v1/admin/system-health/connection-check"


def _app(orchestrator: MagicMock) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "admin-1"
        return await call_next(request)

    app.dependency_overrides[system_health.require_platform_admin] = lambda: None
    app.state.grpc_pool = MagicMock(orchestrator=orchestrator)
    app.include_router(system_health.router)
    return app


def _orchestrator(answer: Any) -> MagicMock:  # noqa: ANN401
    orchestrator = MagicMock()
    orchestrator.check_claude_connection = AsyncMock(
        side_effect=answer if isinstance(answer, Exception) else None,
        return_value=None if isinstance(answer, Exception) else answer,
    )
    return orchestrator


def _answered() -> CheckClaudeConnectionResponse:
    return CheckClaudeConnectionResponse(
        verdict="answered", answered_by=["gpt-5-codex"], base_url="http://proxy.corp:8317",
        cli_version="2.1.281 (Claude Code)", seconds=2.25, process="agent-job-worker",
    )


def test_the_verdict_reaches_the_page_field_by_field() -> None:
    orchestrator = _orchestrator(_answered())

    response = TestClient(_app(orchestrator)).post(_PATH)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "verdict": "answered", "reason": "", "answered_by": ["gpt-5-codex"],
        "base_url": "http://proxy.corp:8317", "cli_version": "2.1.281 (Claude Code)",
        "cli_version_problem": "", "seconds": 2.25, "process": "agent-job-worker",
    }


def test_every_key_the_route_builds_is_declared_by_its_response_model() -> None:
    """The response model is a filter: a key it does not declare is dropped without a word."""
    response = TestClient(_app(_orchestrator(_answered()))).post(_PATH)

    assert set(response.json()) == set(ConnectionCheckResponse.model_fields)


def test_the_transport_waits_for_the_check_s_own_budget() -> None:
    orchestrator = _orchestrator(_answered())

    TestClient(_app(orchestrator)).post(_PATH)

    call = orchestrator.check_claude_connection.await_args
    assert call.kwargs["timeout"] == deadline_for_budget(CONNECTION_CHECK_BUDGET_SECONDS)
    request = call.args[0]
    assert request.timeout_seconds == CONNECTION_CHECK_BUDGET_SECONDS
    assert request.user_id == "admin-1"


def test_a_check_that_could_not_run_is_503_with_the_orchestrator_s_sentence() -> None:
    orchestrator = _orchestrator(GRPCError(
        grpclib.const.Status.UNAVAILABLE,
        "the connection check could not run: no agent-job-worker took run_claude_connection_check "
        "within 60 s — the host agent-job-worker is not running",
    ))

    response = TestClient(_app(orchestrator)).post(_PATH)

    assert response.status_code == 503
    assert "agent-job-worker is not running" in response.json()["detail"]


def test_a_model_that_did_not_answer_is_200_with_its_words() -> None:
    orchestrator = _orchestrator(CheckClaudeConnectionResponse(
        verdict="not_answered", reason="API Error: 401 invalid token", process="agent-job-worker",
    ))

    response = TestClient(_app(orchestrator)).post(_PATH)

    assert response.status_code == 200
    assert response.json()["verdict"] == "not_answered"
    assert response.json()["reason"] == "API Error: 401 invalid token"


@pytest.mark.parametrize("query", ["?force=1"])
def test_an_unknown_query_parameter_is_refused(query: str) -> None:
    response = TestClient(_app(_orchestrator(_answered()))).post(_PATH + query)

    assert response.status_code == 400
