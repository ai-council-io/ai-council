"""Tests for the chat-history REST endpoints (workspace chat persist).

Coverage:
* ``POST /api/v1/tasks/{id}/messages`` dispatches to the orchestrator and
  returns 202 — and writes NO chat row itself. The ``user_message`` row is
  owned by the orchestrator's ``submit_user_prompt`` (the single choke point
  every submit path funnels through); a gateway-side write here would be the
  exact two-owner defect that left orchestrator-only transcripts without
  their question (2026-08-06).
* ``GET /api/v1/tasks/{id}/messages`` enforces ownership and returns 404
  for foreign tasks; the success path decodes payload/attachments JSON.
* ``GET`` returns 404 when the task does not exist.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import GetTaskTokenSummaryResponse
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


@dataclass
class _ProtoTask:
    id: str = "task-1"
    user_id: str = "user-1"
    project_id: str = "project-1"
    vm_id: str = "vm-1"
    branch: str = "main"
    base_commit: str = ""
    stand_path: str = ""
    status: str = "active"
    backend_config_json: str = "{}"
    created_at: int = 1_700_000_000
    updated_at: int = 1_700_000_000
    name: str = ""
    error_message: str = ""


@dataclass
class _GetTaskResp:
    task: _ProtoTask = field(default_factory=_ProtoTask)


@dataclass
class _SubmitResp:
    prompt_request_id: str = "prompt-test"


@dataclass
class _Timestamp:
    seconds: int = 1_700_000_000


@dataclass
class _ProtoChatMessage:
    id: int = 1
    task_id: str = "task-1"
    user_id: str = "user-1"
    project_id: str = "project-1"
    session_id: str = ""
    prompt_request_id: str = "prompt-1"
    role: str = "user"
    kind: str = "user_message"
    content: str = "hi"
    payload_json: str = ""
    attachments_json: str = ""
    seq: int = 1
    change_seq: int = 1
    turn_seq: int = 0
    created_at: _Timestamp = field(default_factory=_Timestamp)


@dataclass
class _ListChatMessagesResp:
    messages: list[_ProtoChatMessage] = field(default_factory=list)
    #: What the window HIDES. Carried on every read since 2026-08-21, when a
    #: 684-row task rendered 500 rows and said nothing about the rest.
    has_more_before: bool = False
    oldest_seq: int = 0
    latest_change_seq: int = 0
    total_count: int = 0


@dataclass
class _AppendChatMessageResp:
    message: _ProtoChatMessage = field(default_factory=_ProtoChatMessage)


def _make_app(
    *,
    user_id: str | None = "user-1",
    get_task_return: _GetTaskResp | None = None,
    list_messages_return: _ListChatMessagesResp | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_task = AsyncMock(return_value=get_task_return or _GetTaskResp())
    state.append_chat_message = AsyncMock(
        return_value=_AppendChatMessageResp(),
    )
    state.list_chat_messages = AsyncMock(
        return_value=list_messages_return or _ListChatMessagesResp(),
    )
    state.get_task_token_summary = AsyncMock(return_value=GetTaskTokenSummaryResponse())
    pool.state = state

    orch = AsyncMock()
    orch.submit_user_prompt = AsyncMock(return_value=_SubmitResp())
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


@pytest.mark.asyncio
class TestSubmitMessagePersistence:
    async def test_404_for_foreign_user(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(_ProtoTask(user_id="other-user")),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/messages",
                json={"content": "intrusion"},
            )
        assert resp.status_code == 404
        # Orchestrator must not be touched on ownership failure.
        pool.orchestrator.submit_user_prompt.assert_not_awaited()

    async def test_dispatches_and_writes_no_question_row(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/messages",
                json={"content": "hello agent", "attachments": ["/x.txt"]},
            )
        assert resp.status_code == 202
        assert resp.json()["prompt_request_id"] == "prompt-test"
        pool.orchestrator.submit_user_prompt.assert_awaited_once()
        # The question row is the orchestrator's job now — a gateway write
        # here would resurrect the two-owner defect.
        pool.state.append_chat_message.assert_not_awaited()


@pytest.mark.asyncio
class TestSubmitMessageBudgetGate:
    """This route is the composer's fallback when the socket is unusable.

    That makes the budget gate mandatory here: while only the WebSocket
    submitted turns, an ungated REST route was merely unused; the moment the
    UI falls back to it, an ungated route is a way around the cap.
    """

    async def test_refuses_a_turn_once_a_token_cap_is_reached(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                _ProtoTask(backend_config_json='{"token_caps": {"output_tokens": 1000}}'),
            ),
        )
        pool.state.get_task_token_summary = AsyncMock(
            return_value=GetTaskTokenSummaryResponse(output_tokens=1250),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/messages",
                json={"content": "one more turn"},
            )
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "budget_exceeded"
        assert "output 1,250 of 1,000" in resp.json()["detail"]["message"]
        pool.orchestrator.submit_user_prompt.assert_not_awaited()

    async def test_an_uncapped_task_is_never_gated(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/messages",
                json={"content": "no cap here"},
            )
        assert resp.status_code == 202
        pool.orchestrator.submit_user_prompt.assert_awaited_once()
        pool.state.get_task_token_summary.assert_not_awaited()


@pytest.mark.asyncio
class TestListTaskMessages:
    async def test_returns_decoded_history(self) -> None:
        rows = _ListChatMessagesResp(
            messages=[
                _ProtoChatMessage(
                    id=1, kind="user_message", content="hi",
                ),
                _ProtoChatMessage(
                    id=2, kind="assistant_text", content="hello",
                    role="assistant", turn_seq=1,
                    payload_json='{"foo": "bar"}',
                ),
                _ProtoChatMessage(
                    id=3, kind="user_message", content="paths",
                    attachments_json='["/x.txt"]',
                ),
            ],
        )
        app, _ = _make_app(list_messages_return=rows)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/task-1/messages")
        assert resp.status_code == 200
        body = resp.json()
        assert [m["id"] for m in body["messages"]] == [1, 2, 3]
        assert body["messages"][1]["payload"] == {"foo": "bar"}
        assert body["messages"][2]["attachments"] == ["/x.txt"]

    async def test_404_when_task_belongs_to_other_user(self) -> None:
        app, _ = _make_app(
            get_task_return=_GetTaskResp(_ProtoTask(user_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/task-1/messages")
        assert resp.status_code == 404

    async def test_404_when_task_missing(self) -> None:
        # Empty task id signals "no row found" in the proto-mock world.
        app, _ = _make_app(
            get_task_return=_GetTaskResp(_ProtoTask(id="", user_id="")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/task-1/messages")
        assert resp.status_code == 404

    async def test_unauthenticated_401(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/task-1/messages")
        assert resp.status_code == 401

    async def test_limit_clamped_at_2000_in_query(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/tasks/task-1/messages?limit=99999",
            )
        # FastAPI's `Query(le=2000)` rejects out-of-range with 422 —
        # the gateway gate is the first line of defence; the
        # state-service servicer also clamps internally.
        assert resp.status_code == 422
