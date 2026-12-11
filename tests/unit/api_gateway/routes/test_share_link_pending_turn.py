"""Tests for ``POST /api/v1/conversations/{id}/share/link`` — pending-turn path.

If state-service refuses the snapshot because the source has an in-flight
assistant turn (claude-bridge hasn't flushed the batched end-of-turn rows
yet), the gateway must translate the gRPC ``FAILED_PRECONDITION`` to an
HTTP 409 Conflict carrying the user-facing detail. The UI then shows that
detail in a toast so the user knows to wait.

The translation lives in ``_translate_grpc_error`` (extended to handle
status 9) so it benefits every endpoint, not just share/link — but the
share/link route is the one the user actually hits.

Authorization is not this module's subject: it grants itself `project_feature:chat` and nothing
more; the grants are pinned in ``test_the_ai_chat_answers_to_its_own_grants.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.conversations import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions


@pytest.fixture(autouse=True)
def _chat_granted(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "chat")])


@dataclass
class _ProtoConversation:
    id: str = "conv-1"
    user_id: str = "user-1"
    project_id: str = "project-1"
    title: str = "My chat"
    is_snapshot: bool = False
    public_token: str = ""
    forked_from_conversation_id: str = ""
    forked_from_user_id: str = ""
    created_at: object = field(default_factory=lambda: type("Ts", (), {"seconds": 1, "nanos": 0})())
    updated_at: object = field(default_factory=lambda: type("Ts", (), {"seconds": 2, "nanos": 0})())


@dataclass
class _GetConvResp:
    conversation: _ProtoConversation = field(default_factory=_ProtoConversation)


@dataclass
class _ForkResp:
    conversation: _ProtoConversation = field(default_factory=_ProtoConversation)


def _make_app(*, fork_exc: BaseException | None = None) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_conversation = AsyncMock(return_value=_GetConvResp())
    state.fork_conversation = AsyncMock(
        return_value=_ForkResp(
            conversation=_ProtoConversation(id="snap", public_token="abc"),
        ),
        side_effect=fork_exc,
    )
    state.get_project = AsyncMock(return_value=SimpleNamespace(project=SimpleNamespace(
        id="project-1", owner_id="someone-else", company_id="co-1",
    )))
    pool.state = state
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestShareLinkPendingTurn:
    async def test_failed_precondition_maps_to_409(self) -> None:
        # claude-bridge has not yet flushed the assistant batch — state-service
        # surfaces FAILED_PRECONDITION with the user-facing wait message.
        wait_msg = (
            "Wait for the AI response to finish before sharing this "
            "conversation."
        )
        app, pool = _make_app(
            fork_exc=GRPCError(GRPCStatus.FAILED_PRECONDITION, wait_msg),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/conversations/conv-1/share/link",
            )
        assert resp.status_code == 409
        assert resp.json()["detail"] == wait_msg
        pool.state.fork_conversation.assert_awaited_once()

    async def test_happy_path_returns_201(self) -> None:
        # Sanity: a stable conversation produces a snapshot URL.
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/conversations/conv-1/share/link",
            )
        assert resp.status_code == 201
        body = resp.json()
        assert body["token"] == "abc"
        assert body["url"] == "/shared/abc"
        pool.state.fork_conversation.assert_awaited_once()
