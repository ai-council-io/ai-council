"""A workspace task agent writes no drafts, whatever its owner's Draft Mode says (ADR-167).

Decided 2026-09-25: Draft Mode governs what a person creates themselves — in the UI, and through
MCP or the API with their own key. A task agent on a VM is not that person at the keyboard: its
knowledge is already confined to the task's branch until the branch is merged, and a draft would
hide it from the reviewers of that branch as well. The Profile page says exactly this, so the
sentence is only as true as this property.

The property lives in two places, and each is pinned against the REAL code, not a stand-in:
``_create_vm_agent_token`` mints no ``draft_mode`` claim, and the middleware reads draft mode for a
JWT from that claim alone — it never consults the owner's settings on this path, unlike the
``aic_`` key path, which does. The control arm is a session token carrying the claim: the same echo
must read ``True`` there, or a probe that always answers ``False`` would pass the main assertion.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    GetDeveloperVmResponse,
    VmAgentTokenState,
)
from api_gateway.middleware.auth import AuthMiddleware
from api_gateway.routes.auth import _create_vm_agent_token
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test-secret-key-for-unit-tests-32bytes!"
JWT_ALG = "HS256"


def _vm_agent_token() -> str:
    with patch("api_gateway.routes.auth.settings") as s:
        s.jwt_secret = JWT_SECRET
        s.jwt_algorithm = JWT_ALG
        return _create_vm_agent_token(
            user_id="owner-with-draft-mode", vm_id="vm-42", jti="jti-1",
            scopes=["exec"], expires_at=datetime.now(UTC) + timedelta(days=7),
        )


def _echo_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/echo")
    async def echo(request: Request) -> dict:
        return {
            "jwt_type": request.state.jwt_type,
            "draft_mode": request.state.user_draft_mode,
        }

    pool = MagicMock()
    pool.state.get_developer_vm = AsyncMock(return_value=GetDeveloperVmResponse(
        vm=DeveloperVm(id="vm-42", enrollment_status="active", company_id="c-1"),
        token_state=VmAgentTokenState.LIVE,
    ))
    app.state.grpc_pool = pool
    return app


async def _echo(token: str) -> dict:
    with patch("api_gateway.middleware.auth.settings") as s:
        s.jwt_secret = JWT_SECRET
        s.jwt_algorithm = JWT_ALG
        transport = ASGITransport(app=_echo_app())
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/echo", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_the_task_agent_token_carries_no_draft_mode() -> None:
    payload = jwt.decode(_vm_agent_token(), JWT_SECRET, algorithms=[JWT_ALG])
    assert payload["type"] == "vm_agent"
    assert "draft_mode" not in payload, (
        "a vm_agent token now carries draft_mode: task agents would write drafts, and the "
        "Profile page's Draft Mode text (ADR-167) is no longer true"
    )


@pytest.mark.asyncio
async def test_a_request_from_a_task_agent_is_never_in_draft_mode() -> None:
    body = await _echo(_vm_agent_token())
    assert body == {"jwt_type": "vm_agent", "draft_mode": False}


@pytest.mark.asyncio
async def test_control_a_session_carrying_draft_mode_is_read_as_such() -> None:
    session = jwt.encode(
        {"sub": "owner-with-draft-mode", "type": "session", "draft_mode": True,
         "exp": time.time() + 600},
        JWT_SECRET, algorithm=JWT_ALG,
    )
    body = await _echo(session)
    assert body == {"jwt_type": "session", "draft_mode": True}
