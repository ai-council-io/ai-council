"""Tests for the workspace chat WebSocket + non-WS REST surface (P6.5, T6.10.f).

Covers:

* `_prompt_event_to_ui_json` — exhaustive 11-variant mapping.
* `_authenticate_ws` — query-param JWT validation (missing / expired /
  bad type / empty sub).
* `_resolve_task_ownership` — happy + ownership mismatch + missing task +
  missing vm_id.
* WS round-trip via Starlette TestClient: auth_ok handshake,
  user_message → orchestrator.submit_user_prompt → prompt_request_id
  echo + StreamPromptEvents events forwarded as JSON.
* WS cancel / answer_permission / answer_question dispatch.
* REST `POST /tasks/{id}/messages` happy + 4xx + 5xx.
* REST `POST /tasks/{id}/attachments` placeholder returns 501 with
  the locked wire shape.

Mocks:
* `state.get_task` returns a stub Task with vm_id.
* `orchestrator.submit_user_prompt` returns a stub
  SubmitUserPromptResponse(prompt_request_id="prompt-test").
* `agent_gateway.stream_prompt_events` is an async-iterator yielding a
  fixed sequence of PromptEvent protos.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    CopyAttachmentResponse,
    ErrorEvent,
    ModelTokens,
    PermissionRequestEvent,
    PromptEvent,
    QuestionOutcomeEvent,
    QuestionRaisedEvent,
    RateLimitStatusEvent,
    RpcResponse,
    SessionStartedEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    TokenUsage,
    ToolResultEvent,
    ToolStartEvent,
    TurnCompleteEvent,
    WarningEvent,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    DeliveryOutcome as OrcDeliveryOutcome,
)
from ai_council_proto.ai_council.state.v1 import GetTaskTokenSummaryResponse
from ai_council_proto.ai_council.task_workspace.v1 import (
    TaskDiffEvent,
)
from ai_council_shared.prompt_events import tokens_payload
from api_gateway.config import settings
from api_gateway.extension import GatewayExtension, SocketRefused
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.task_ws import (
    _authenticate_ws,
    _handle_user_message,
    _prompt_event_to_ui_json,
    _resolve_task_ownership,
    _WSAuthError,
)
from api_gateway.routes.task_ws import (
    router as ws_router,
)
from api_gateway.routes.tasks import router as tasks_router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib import Status as GrpcStatus
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


@dataclass
class _Task:
    id: str = "11111111-1111-4111-8111-111111111111"
    user_id: str = "user-1"
    vm_id: str = "vm-1"
    project_id: str = "project-1"
    # JSON backend_config — the budget gate reads its ``token_caps``. Default carries none.
    backend_config_json: str = '{"provider": "claude-code", "model": "claude-sonnet-4"}'


@dataclass
class _GetTaskResp:
    task: _Task = field(default_factory=_Task)


@dataclass
class _SubmitResp:
    prompt_request_id: str = "prompt-test"


@dataclass
class _CancelResp:
    outcome: int = int(OrcDeliveryOutcome.DELIVERED)
    detail: str = ""


@dataclass
class _AnswerResp:
    """The orchestrator's verdict, int-shaped exactly as a constructed one is.

    betterproto coerces an enum field to a plain int on construction and gives
    back the enum only on wire decode, so a handler comparing with ``is`` would
    pass against real gRPC and fail here. Keeping the double int-shaped is what
    holds the handler to ``==``.
    """

    outcome: int = int(OrcDeliveryOutcome.DELIVERED)
    detail: str = ""


def _mint_token(
    *, sub: str = "user-1", jwt_type: str = "session", exp_offset: int = 3600,
) -> str:
    payload: dict[str, Any] = {
        "sub": sub,
        "exp": int(time.time()) + exp_offset,
        "type": jwt_type,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def _build_pool(
    *,
    get_task_resp: _GetTaskResp | None = None,
    get_task_exc: BaseException | None = None,
    submit_resp: _SubmitResp | None = None,
    submit_exc: BaseException | None = None,
    stream_events: list[PromptEvent] | None = None,
    cancel_resp: _CancelResp | None = None,
    cancel_exc: BaseException | None = None,
    answer_resp: _AnswerResp | None = None,
    dispatch_resp: DispatchToAgentResponse | None = None,
    dispatch_exc: BaseException | None = None,
    set_session_exc: BaseException | None = None,
    task_diff_events: list[TaskDiffEvent] | None = None,
    token_summary: GetTaskTokenSummaryResponse | None = None,
    token_summary_exc: BaseException | None = None,
    chat_messages: list[Any] | None = None,
) -> MagicMock:
    pool = MagicMock()
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()

    state = AsyncMock()
    state.get_task = AsyncMock(
        return_value=get_task_resp or _GetTaskResp(),
        side_effect=get_task_exc,
    )
    state.set_task_session_id = AsyncMock(
        return_value=MagicMock(updated=True),
        side_effect=set_session_exc,
    )
    # The token-cap gate (``api_gateway.task_submit``). Default: nothing spent (the gate never fires unless
    # ``token_caps`` is also in backend_config_json).
    state.get_task_token_summary = AsyncMock(
        return_value=token_summary or GetTaskTokenSummaryResponse(),
        side_effect=token_summary_exc,
    )
    # The turn's own rows — read when a live prompt stream ends without a
    # terminal, so the persisted terminal can be replayed onto the socket.
    # A TARGETED read: asking for a tail window and searching it meant a turn
    # whose terminal had fallen out of that window read as still in flight.
    state.get_turn_chat_rows = AsyncMock(
        return_value=MagicMock(messages=chat_messages or []),
    )
    pool.state = state

    orch = AsyncMock()
    orch.submit_user_prompt = AsyncMock(
        return_value=submit_resp or _SubmitResp(),
        side_effect=submit_exc,
    )
    orch.cancel_turn = AsyncMock(
        return_value=cancel_resp or _CancelResp(),
        side_effect=cancel_exc,
    )
    orch.answer_permission = AsyncMock(
        return_value=answer_resp or _AnswerResp(),
    )
    orch.answer_question = AsyncMock(
        return_value=answer_resp or _AnswerResp(),
    )
    pool.orchestrator = orch

    agent_gw = MagicMock()
    events_to_yield = stream_events or []

    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[PromptEvent]:
        for e in events_to_yield:
            yield e

    agent_gw.stream_prompt_events = _stream
    agent_gw.dispatch_to_agent = AsyncMock(
        return_value=dispatch_resp,
        side_effect=dispatch_exc,
    )
    pool.agent_gateway = agent_gw

    # T-WD-010-bridge — task-workspace push channel.  Default to an
    # immediately-finishing async iterator so existing tests don't see
    # the bridge crash on a MagicMock when the WS handler spawns it.
    # Tests that exercise the bridge pass ``task_diff_events`` to feed
    # the stream.
    task_workspace = MagicMock()
    diff_events_to_yield = task_diff_events or []

    async def _watch(*_args: Any, **_kwargs: Any) -> AsyncIterator[TaskDiffEvent]:
        for ev in diff_events_to_yield:
            yield ev

    task_workspace.watch_task_diff = _watch
    pool.task_workspace = task_workspace

    return pool


def _ok_dispatch_resp(
    *,
    path: str = "/var/lib/council-agent/dev/11111111-1111-4111-8111-111111111111/.attachments/abc-x.png",
    stored_filename: str = "abc-x.png",
    size_bytes: int = 7,
    error: str = "",
) -> DispatchToAgentResponse:
    """Build a DispatchToAgentResponse wrapping a CopyAttachmentResponse."""
    return DispatchToAgentResponse(
        rpc_response=RpcResponse(
            request_id="ignored",
            error=error,
            copy_attachment=CopyAttachmentResponse(
                path=path,
                stored_filename=stored_filename,
                size_bytes=size_bytes,
            ),
        ),
    )


def _build_app(pool: MagicMock, extension: GatewayExtension | None = None) -> FastAPI:
    # Mirror prod app construction: global dependencies run on WS routes too,
    # so skipping them here would hide handshake-breaking bugs (as happened
    # with the Request-typed uuid guard killing every WS upgrade).
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    app.state.grpc_pool = pool
    app.state.extension = extension if extension is not None else GatewayExtension()

    # Bypass HTTP middleware auth gate by stamping user_id directly.
    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        return await call_next(request)

    app.include_router(tasks_router)
    app.include_router(ws_router)
    return app


# ---------------------------------------------------------------------------
# _prompt_event_to_ui_json — exhaustive variant coverage
# ---------------------------------------------------------------------------


class TestPromptEventSerializer:
    def test_session_started(self) -> None:
        e = PromptEvent(
            request_id="r1",
            session_started=SessionStartedEvent(session_id="s", model="sonnet"),
        )
        out = _prompt_event_to_ui_json(e)
        assert out == {
            "prompt_request_id": "r1",
            "type": "session_started",
            "session_id": "s",
            "model": "sonnet",
        }

    def test_text_delta(self) -> None:
        e = PromptEvent(request_id="r1", text_delta=TextDeltaEvent(text="hi"))
        assert _prompt_event_to_ui_json(e) == {
            "prompt_request_id": "r1", "type": "text_delta", "text": "hi",
        }

    def test_thinking_delta(self) -> None:
        e = PromptEvent(
            request_id="r1", thinking_delta=ThinkingDeltaEvent(text="t..."),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "thinking_delta"
        assert out["text"] == "t..."

    def test_tool_start_with_json_input(self) -> None:
        e = PromptEvent(
            request_id="r1",
            tool_start=ToolStartEvent(
                tool_use_id="tu",
                tool="Read",
                input_json='{"file_path": "/x"}',
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out == {
            "prompt_request_id": "r1",
            "type": "tool_start",
            "tool_use_id": "tu",
            "tool": "Read",
            "input": {"file_path": "/x"},
        }

    def test_tool_start_with_corrupt_json_falls_back(self) -> None:
        e = PromptEvent(
            request_id="r1",
            tool_start=ToolStartEvent(
                tool_use_id="tu", tool="Bash", input_json="not json",
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["input"] == {"_raw": "not json"}

    def test_tool_result(self) -> None:
        e = PromptEvent(
            request_id="r1",
            tool_result=ToolResultEvent(
                tool_use_id="tu", content="ok", is_error=False,
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "tool_result"
        assert out["is_error"] is False

    def test_turn_complete_carries_the_tokens_the_row_stores(self) -> None:
        """The live frame and the history a reload hydrates are one shape: the persisted row's own
        projection, tokens by model and kind, no price."""
        usage = TokenUsage(reported=True, models=[ModelTokens(model="claude-sonnet-5-5", output_tokens=7)])
        e = PromptEvent(
            request_id="r1",
            turn_complete=TurnCompleteEvent(session_id="s", duration_ms=500, usage=usage),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "turn_complete"
        assert (out["session_id"], out["duration_ms"]) == ("s", 500)
        assert out["tokens"] == tokens_payload(usage)
        assert "cost_usd" not in out

    def test_an_error_carries_the_tokens_its_leg_spent(self) -> None:
        usage = TokenUsage(reported=True, models=[ModelTokens(model="m", input_tokens=3)])
        out = _prompt_event_to_ui_json(
            PromptEvent(request_id="r1", error=ErrorEvent(message="oops", code="failed", usage=usage)),
        )
        assert out is not None and out["tokens"] == tokens_payload(usage)

    def test_error(self) -> None:
        e = PromptEvent(
            request_id="r1", error=ErrorEvent(message="oops", code="failed"),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "error"
        assert out["code"] == "failed"

    def test_warning(self) -> None:
        e = PromptEvent(
            request_id="r1", warning=WarningEvent(message="m", code="trunc"),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "warning"

    def test_rate_limit_status(self) -> None:
        e = PromptEvent(
            request_id="r1",
            rate_limit_status=RateLimitStatusEvent(
                status="warning",
                rate_limit_type="five_hour",
                resets_at=1_700_000_000,
                is_using_overage=False,
                overage_disabled_reason="",
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "rate_limit_status"
        assert out["rate_limit_type"] == "five_hour"

    def test_permission_request(self) -> None:
        e = PromptEvent(
            request_id="r1",
            permission_request=PermissionRequestEvent(
                request_id="perm-1", prompt="rm temp", destructive=True,
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "permission_request"
        assert out["destructive"] is True

    def test_question_raised(self) -> None:
        e = PromptEvent(
            request_id="r1",
            question_raised=QuestionRaisedEvent(
                question_id="q-1", question="which file?",
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "question_raised"
        assert out["question"] == "which file?"

    def test_question_outcome(self) -> None:
        # The verdict on an answered card. Without it the UI can only report
        # that the answer was DELIVERED, which is how a refused sign-in code
        # rendered as a green tick (2026-08-18, task 0b5ef2ec).
        e = PromptEvent(
            request_id="r1",
            question_outcome=QuestionOutcomeEvent(
                question_id="q-1", status="rejected",
                message="That is the sign-in link, not the code.",
            ),
        )
        out = _prompt_event_to_ui_json(e)
        assert out is not None
        assert out["type"] == "question_outcome"
        assert out["question_id"] == "q-1"
        assert out["status"] == "rejected"
        assert out["message"] == "That is the sign-in link, not the code."


# ---------------------------------------------------------------------------
# _authenticate_ws guard clauses
# ---------------------------------------------------------------------------


class _FakeWS:
    """Minimal duck-typed stand-in for FastAPI WebSocket — only fields
    used by ``_authenticate_ws``."""

    def __init__(self, query: dict[str, str]) -> None:
        self.query_params = query


class TestAuthenticateWs:
    def test_missing_token_raises(self) -> None:
        with pytest.raises(_WSAuthError) as exc_info:
            _authenticate_ws(_FakeWS({}))  # type: ignore[arg-type]
        assert exc_info.value.code == 4401

    def test_expired_token_raises(self) -> None:
        token = _mint_token(exp_offset=-1)
        with pytest.raises(_WSAuthError) as exc_info:
            _authenticate_ws(_FakeWS({"token": token}))  # type: ignore[arg-type]
        assert exc_info.value.code == 4401
        assert "expired" in exc_info.value.reason

    def test_invalid_signature_raises(self) -> None:
        bad = jwt.encode(
            {"sub": "u", "type": "session"}, "a-different-secret-of-hs256-length",
            algorithm=settings.jwt_algorithm,
        )
        with pytest.raises(_WSAuthError) as exc_info:
            _authenticate_ws(_FakeWS({"token": bad}))  # type: ignore[arg-type]
        assert exc_info.value.code == 4401

    def test_vm_agent_token_rejected(self) -> None:
        token = _mint_token(jwt_type="vm_agent")
        with pytest.raises(_WSAuthError) as exc_info:
            _authenticate_ws(_FakeWS({"token": token}))  # type: ignore[arg-type]
        assert exc_info.value.code == 4403

    def test_session_token_returns_user_id(self) -> None:
        token = _mint_token(sub="user-42")
        assert _authenticate_ws(_FakeWS({"token": token})) == "user-42"  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# _resolve_task_ownership
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestResolveTaskOwnership:
    async def test_returns_vm_id_on_match(self) -> None:
        pool = _build_pool(
            get_task_resp=_GetTaskResp(_Task(user_id="user-1", vm_id="vm-X")),
        )
        vm = await _resolve_task_ownership(pool, "11111111-1111-4111-8111-111111111111", "user-1")
        assert vm == "vm-X"

    async def test_ownership_mismatch_raises(self) -> None:
        pool = _build_pool(
            get_task_resp=_GetTaskResp(_Task(user_id="other-user")),
        )
        with pytest.raises(_WSAuthError) as exc_info:
            await _resolve_task_ownership(pool, "11111111-1111-4111-8111-111111111111", "user-1")
        assert exc_info.value.code == 4403

    async def test_missing_vm_id_raises(self) -> None:
        pool = _build_pool(get_task_resp=_GetTaskResp(_Task(vm_id="")))
        with pytest.raises(_WSAuthError) as exc_info:
            await _resolve_task_ownership(pool, "11111111-1111-4111-8111-111111111111", "user-1")
        assert exc_info.value.code == 4404


# ---------------------------------------------------------------------------
# Budget gate (P9, T9.5.a)
# ---------------------------------------------------------------------------


class _CapturingWS:
    """Async send_json capture for the user_message gate test."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, obj: dict[str, Any]) -> None:
        self.sent.append(obj)


@pytest.mark.asyncio
class TestUserMessageBudgetGate:
    """The socket's half of the token-cap gate; the gate itself is in
    ``tests/unit/api_gateway/test_a_task_budget_is_caps_per_kind_of_token.py``."""

    async def test_a_reached_cap_answers_a_frame_naming_it_and_submits_nothing(self) -> None:
        pool = _build_pool(
            get_task_resp=_GetTaskResp(_Task(backend_config_json='{"token_caps": {"output_tokens": 1000}}')),
            token_summary=GetTaskTokenSummaryResponse(output_tokens=1500, turns_with_tokens=4),
        )
        ws = _CapturingWS()
        await _handle_user_message(
            pool, ws, "11111111-1111-4111-8111-111111111111", "vm-1", "user-1",  # type: ignore[arg-type]
            {"content": "do more work"}, set(), set(),
        )
        (frame,) = [m for m in ws.sent if m["type"] == "budget_exceeded"]
        assert frame["reached"] == [{"kind": "output_tokens", "cap": 1000, "spent": 1500}]
        assert frame["turns_without_tokens"] == 0
        assert "output 1,500 of 1,000" in frame["message"]
        pool.orchestrator.submit_user_prompt.assert_not_awaited()

    async def test_under_the_caps_the_turn_is_submitted(self) -> None:
        pool = _build_pool(
            get_task_resp=_GetTaskResp(_Task(backend_config_json='{"token_caps": {"output_tokens": 1000}}')),
            token_summary=GetTaskTokenSummaryResponse(output_tokens=10),
        )
        ws = _CapturingWS()
        bg: set[Any] = set()
        await _handle_user_message(
            pool, ws, "11111111-1111-4111-8111-111111111111", "vm-1", "user-1",  # type: ignore[arg-type]
            {"content": "keep going"}, bg, set(),
        )
        pool.orchestrator.submit_user_prompt.assert_awaited_once()
        assert not any(m["type"] == "budget_exceeded" for m in ws.sent)
        for t in list(bg):
            t.cancel()


class TestWebSocketHappyPath:
    def test_handshake_sends_auth_ok(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            msg = ws.receive_json()
            assert msg == {"type": "auth_ok"}

    def test_user_message_dispatches_and_streams(self) -> None:
        events = [
            PromptEvent(
                request_id="prompt-test",
                session_started=SessionStartedEvent(
                    session_id="s1", model="sonnet",
                ),
            ),
            PromptEvent(
                request_id="prompt-test", text_delta=TextDeltaEvent(text="hi"),
            ),
            PromptEvent(
                request_id="prompt-test",
                turn_complete=TurnCompleteEvent(
                    session_id="s1", duration_ms=10,
                ),
            ),
        ]
        pool = _build_pool(stream_events=events)
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}
            ws.send_json({
                "type": "user_message", "content": "hello", "attachments": [],
            })
            # First server frame: prompt_request_id echo.
            ack = ws.receive_json()
            assert ack == {
                "type": "prompt_request_id", "prompt_request_id": "prompt-test",
            }
            # Then the streamed events (3 frames).
            received: list[dict[str, Any]] = []
            for _ in range(3):
                received.append(ws.receive_json())
            assert received[0]["type"] == "session_started"
            assert received[1]["type"] == "text_delta"
            assert received[1]["text"] == "hi"
            assert received[2]["type"] == "turn_complete"

        # Orchestrator was called once with the right shape.
        pool.orchestrator.submit_user_prompt.assert_awaited_once()
        sent_req = pool.orchestrator.submit_user_prompt.await_args.args[0]
        assert sent_req.task_id == "11111111-1111-4111-8111-111111111111"
        assert sent_req.message == "hello"

        # T6.10.h — session_id from session_started gets persisted to
        # task.session_id so subsequent turns can resume.
        pool.state.set_task_session_id.assert_awaited_once()
        persist_req = pool.state.set_task_session_id.await_args.args[0]
        assert persist_req.task_id == "11111111-1111-4111-8111-111111111111"
        assert persist_req.session_id == "s1"

    def test_resume_stream_reattaches_subscriber_to_in_flight_turn(self) -> None:
        # A reconnecting browser (reload / network blip) lands on a turn already
        # in flight. It sends resume_stream so the turn's continuation streams
        # live instead of only surfacing on a manual reload — the gateway must
        # spawn a StreamPromptEvents subscriber even though no user_message was
        # sent on this socket.
        events = [
            PromptEvent(
                request_id="prompt-test", text_delta=TextDeltaEvent(text="resumed"),
            ),
            PromptEvent(
                request_id="prompt-test",
                turn_complete=TurnCompleteEvent(
                    session_id="s1", duration_ms=1,
                ),
            ),
        ]
        pool = _build_pool(stream_events=events)
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}
            ws.send_json({
                "type": "resume_stream", "prompt_request_id": "prompt-test",
            })
            # No prompt_request_id ack (no new submit) — straight to the stream.
            first = ws.receive_json()
            assert first["type"] == "text_delta"
            assert first["text"] == "resumed"
            assert ws.receive_json()["type"] == "turn_complete"
        # resume_stream must NOT submit a new prompt.
        pool.orchestrator.submit_user_prompt.assert_not_awaited()

    def test_stream_with_no_terminal_replays_the_persisted_one(self) -> None:
        """Regression (incident b2d6b03a): a silent EOF must not hang the UI.

        agent-gateway ends ``StreamPromptEvents`` with a bare EOF for a turn it
        knows nothing about — the agent never connected, so the dispatch never
        landed and no event will ever stream. The turn IS over and its terminal
        row is already durable, but the UI's completion oracle is a terminal
        event, so without replaying it the chat sits on "agent is thinking"
        forever.
        """
        terminal = MagicMock(
            prompt_request_id="prompt-test",
            kind="error",
            content="The workspace agent could not be reached.",
            payload_json='{"code": "dispatch_failed"}',
        )
        pool = _build_pool(stream_events=[], chat_messages=[terminal])
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}
            ws.send_json({
                "type": "user_message", "content": "hello", "attachments": [],
            })
            assert ws.receive_json()["type"] == "prompt_request_id"
            settled = ws.receive_json()
        assert settled["type"] == "error"
        assert settled["code"] == "dispatch_failed"
        assert "could not be reached" in settled["message"]
        assert settled["prompt_request_id"] == "prompt-test"

    def test_stream_with_a_live_terminal_does_not_replay_history(self) -> None:
        """The normal path must not read history or double-send a terminal."""
        events = [
            PromptEvent(
                request_id="prompt-test",
                turn_complete=TurnCompleteEvent(
                    session_id="s1", duration_ms=10,
                ),
            ),
        ]
        pool = _build_pool(stream_events=events)
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}
            ws.send_json({
                "type": "user_message", "content": "hello", "attachments": [],
            })
            assert ws.receive_json()["type"] == "prompt_request_id"
            assert ws.receive_json()["type"] == "turn_complete"
        pool.state.get_turn_chat_rows.assert_not_awaited()

    def test_session_id_persistence_failure_does_not_break_stream(self) -> None:
        """state-service flap during set_task_session_id is best-effort.

        The chat stream must keep flowing even when persistence fails —
        worst case the next turn re-runs as a fresh session.
        """
        events = [
            PromptEvent(
                request_id="prompt-test",
                session_started=SessionStartedEvent(
                    session_id="s1", model="sonnet",
                ),
            ),
            PromptEvent(
                request_id="prompt-test", text_delta=TextDeltaEvent(text="hi"),
            ),
            PromptEvent(
                request_id="prompt-test",
                turn_complete=TurnCompleteEvent(
                    session_id="s1", duration_ms=10,
                ),
            ),
        ]
        pool = _build_pool(
            stream_events=events,
            set_session_exc=GRPCError(GrpcStatus.UNAVAILABLE, "state down"),
        )
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}
            ws.send_json({"type": "user_message", "content": "hello"})
            ws.receive_json()  # prompt_request_id ack
            received = [ws.receive_json() for _ in range(3)]
        # Stream still delivered all three frames despite the persistence
        # error.  session_id_set was still attempted.
        assert received[0]["type"] == "session_started"
        assert received[2]["type"] == "turn_complete"
        pool.state.set_task_session_id.assert_awaited_once()

    def test_cancel_dispatches_to_orchestrator(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            ws.receive_json()  # auth_ok
            ws.send_json({"type": "cancel", "prompt_request_id": "prompt-test"})
            # No server response on success — give the dispatch a tick.
            time.sleep(0.05)
        pool.orchestrator.cancel_turn.assert_awaited_once()
        cancel_req = pool.orchestrator.cancel_turn.await_args.args[0]
        assert cancel_req.task_id == "11111111-1111-4111-8111-111111111111"
        assert cancel_req.prompt_request_id == "prompt-test"

    def test_answer_permission_dispatches(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            ws.receive_json()
            ws.send_json({
                "type": "answer_permission",
                "prompt_request_id": "prompt-test",
                "request_id": "perm-42",
                "decision": "allow",
            })
            time.sleep(0.05)
        pool.orchestrator.answer_permission.assert_awaited_once()
        req = pool.orchestrator.answer_permission.await_args.args[0]
        assert req.decision == "allow"
        assert req.request_id == "perm-42"

    def test_answer_question_dispatches(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            ws.receive_json()
            ws.send_json({
                "type": "answer_question",
                "prompt_request_id": "prompt-test",
                "question_id": "q-7",
                "answer": "user reply",
            })
            time.sleep(0.05)
        pool.orchestrator.answer_question.assert_awaited_once()
        req = pool.orchestrator.answer_question.await_args.args[0]
        assert req.question_id == "q-7"
        assert req.answer == "user reply"


class TestTheSocketReportsUndeliveredControlFrames:
    """A frame the runner never got must not look like one it did.

    This socket used to discard the orchestrator's verdict entirely and write
    the resolution row unconditionally: a permission decision nobody applied
    was, in history and after a reload, indistinguishable from one that was
    applied. Same silence that cost task 836b87d2 two days.
    """

    def _connect(self, pool: MagicMock) -> Any:  # noqa: ANN401
        client = TestClient(_build_app(pool))
        return client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111"
            f"?token={_mint_token()}",
        )

    def test_a_permission_nobody_heard_is_reported_and_not_recorded(self) -> None:
        pool = _build_pool(
            answer_resp=_AnswerResp(
                outcome=int(OrcDeliveryOutcome.NO_LISTENER),
                detail="no runner for this turn",
            ),
        )
        with self._connect(pool) as ws:
            ws.receive_json()  # auth_ok
            ws.send_json({
                "type": "answer_permission",
                "prompt_request_id": "prompt-test",
                "request_id": "perm-42",
                "decision": "allow",
            })
            frame = ws.receive_json()

        assert frame["type"] == "error"
        assert frame["code"] == "answer_error"
        assert "no runner for this turn" in frame["message"]
        # The row would claim the worker acted on a decision it never saw.
        pool.state.append_chat_message.assert_not_awaited()

    def test_an_unreachable_agent_is_reported_on_the_socket(self) -> None:
        pool = _build_pool(
            answer_resp=_AnswerResp(
                outcome=int(OrcDeliveryOutcome.UNREACHABLE),
                detail="no agent connected",
            ),
        )
        with self._connect(pool) as ws:
            ws.receive_json()
            ws.send_json({
                "type": "answer_question",
                "prompt_request_id": "prompt-test",
                "question_id": "q-7",
                "answer": "reply",
            })
            frame = ws.receive_json()

        assert frame["code"] == "answer_error"
        pool.state.append_chat_message.assert_not_awaited()

    def test_a_cancel_that_reached_nobody_says_so(self) -> None:
        """The stop button must not look like it worked while a worker runs."""
        pool = _build_pool(
            cancel_resp=_CancelResp(
                outcome=int(OrcDeliveryOutcome.UNREACHABLE),
                detail="no agent connected",
            ),
        )
        with self._connect(pool) as ws:
            ws.receive_json()
            ws.send_json({"type": "cancel", "prompt_request_id": "prompt-test"})
            frame = ws.receive_json()

        assert frame["type"] == "error"
        assert frame["code"] == "cancel_error"


class TestWebSocketRejection:
    def test_missing_token_closes(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        with client.websocket_connect("/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111") as ws:
            # Server sends error_auth then closes.  Reading after close
            # raises WebSocketDisconnect.
            err = ws.receive_json()
            assert err["type"] == "error_auth"

    def test_unknown_message_type_returns_error(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            ws.receive_json()  # auth_ok
            ws.send_json({"type": "not_a_real_op"})
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["code"] == "unknown_type"

    def test_invalid_json_returns_error(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            ws.receive_json()
            ws.send_text("not json at all")
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["code"] == "invalid_json"


# ---------------------------------------------------------------------------
# T-WD-010-bridge — task_diff_changed forwarding from WatchTaskDiff
# ---------------------------------------------------------------------------


class TestTaskDiffChangedBridge:
    """Verify the WS forwards events from ``task_workspace.WatchTaskDiff``
    as ``task_diff_changed`` JSON envelopes — the push channel that
    drives the UI's diff invalidation."""

    def test_forwards_task_diff_event_as_envelope(self) -> None:
        """A single TaskDiffEvent shows up as one JSON frame on the WS."""
        events = [
            TaskDiffEvent(
                event_type="DIFF_CHANGED",
                head_sha="0123456789abcdef0123456789abcdef01234567",
                working_tree_hash="a" * 64,
                etag="task_workspace:11111111-1111-4111-8111-111111111111:abc:def",
                at_unix_nanos=1_700_000_000_000_000_000,
            ),
        ]
        pool = _build_pool(task_diff_events=events)
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()

        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}

            # The bridge runs in a bg task; the next frame from the
            # server is whichever lands first — auth_ok first, then the
            # diff event (heartbeat is 10s away so it doesn't race).
            received: dict[str, Any] | None = None
            for _ in range(5):  # allow a few unrelated frames
                msg = ws.receive_json()
                if msg.get("type") == "task_diff_changed":
                    received = msg
                    break

        assert received is not None
        assert received == {
            "type": "task_diff_changed",
            "head_sha": "0123456789abcdef0123456789abcdef01234567",
            "working_tree_hash": "a" * 64,
            "etag": "task_workspace:11111111-1111-4111-8111-111111111111:abc:def",
            "at_unix_nanos": 1_700_000_000_000_000_000,
        }

    def test_forwards_each_event_in_order(self) -> None:
        """Multiple events each become a JSON frame, in order."""
        events = [
            TaskDiffEvent(
                event_type="DIFF_CHANGED",
                head_sha="a" * 40,
                working_tree_hash="b" * 64,
                etag="e1",
                at_unix_nanos=100,
            ),
            TaskDiffEvent(
                event_type="DIFF_CHANGED",
                head_sha="a" * 40,
                working_tree_hash="c" * 64,
                etag="e2",
                at_unix_nanos=200,
            ),
        ]
        pool = _build_pool(task_diff_events=events)
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()

        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}

            seen: list[str] = []
            for _ in range(8):
                msg = ws.receive_json()
                if msg.get("type") == "task_diff_changed":
                    seen.append(msg["etag"])
                if len(seen) == 2:
                    break

        assert seen == ["e1", "e2"]

    def test_no_events_does_not_break_chat_path(self) -> None:
        """Empty WatchTaskDiff stream (no edits while WS is open) is
        the typical case — must not interfere with the chat path."""
        pool = _build_pool()  # default: no diff events
        app = _build_app(pool)
        client = TestClient(app)
        token = _mint_token()

        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={token}",
        ) as ws:
            # auth_ok still lands; nothing else from the bridge.
            assert ws.receive_json() == {"type": "auth_ok"}


# ---------------------------------------------------------------------------
# REST: POST /tasks/{id}/messages
# ---------------------------------------------------------------------------


class TestSubmitMessageRest:
    def test_returns_prompt_request_id(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/messages",
            json={"content": "hi", "attachments": []},
        )
        assert resp.status_code == 202
        assert resp.json() == {"prompt_request_id": "prompt-test"}
        pool.orchestrator.submit_user_prompt.assert_awaited_once()

    def test_empty_content_rejected(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/messages",
            json={"content": "", "attachments": []},
        )
        # pydantic min_length=1 → 422
        assert resp.status_code == 422


class TestAttachmentUpload:
    """POST /tasks/{id}/attachments — full forwarding pipeline (T6.10.h)."""

    def test_happy_path_dispatches_and_returns_path(self) -> None:
        pool = _build_pool(dispatch_resp=_ok_dispatch_resp(size_bytes=7))
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"fakepng", "image/png")},
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["path"].endswith("/abc-x.png")
        assert body["stored_filename"] == "abc-x.png"
        assert body["size_bytes"] == 7
        assert body["original_filename"] == "x.png"
        assert body["mime_type"] == "image/png"

        # Verify the dispatch call carried the right vm_id + payload bytes.
        pool.agent_gateway.dispatch_to_agent.assert_awaited_once()
        call = pool.agent_gateway.dispatch_to_agent.await_args
        req = call.args[0]
        assert req.vm_id == "vm-1"
        assert req.rpc_request.copy_attachment is not None
        assert req.rpc_request.copy_attachment.task_id == "11111111-1111-4111-8111-111111111111"
        assert req.rpc_request.copy_attachment.original_filename == "x.png"
        assert req.rpc_request.copy_attachment.mime_type == "image/png"
        assert req.rpc_request.copy_attachment.content == b"fakepng"

    def test_missing_filename_rejected(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        # Empty filename → FastAPI still passes through but our handler
        # detects + 400's.  Using a tuple with empty filename simulates
        # a malformed multipart upload.
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("", b"x", "image/png")},
        )
        # Starlette's MultipartParser rejects this with 400 before our
        # handler even runs, OR our handler returns 400 — either is fine.
        assert resp.status_code in (400, 422)

    def test_empty_payload_rejected(self) -> None:
        pool = _build_pool()
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"", "image/png")},
        )
        assert resp.status_code == 400
        assert "empty file payload" in resp.json()["detail"]

    def test_owner_mismatch_returns_404(self) -> None:
        """T10.4.followup-d — non-owners see 404 (existence-hiding)
        instead of the legacy 403.  Same semantics applied uniformly
        across all task-scoped endpoints via _require_task_ownership."""
        # Build a task owned by someone else.
        other_owner = _GetTaskResp(task=_Task(user_id="someone-else"))
        pool = _build_pool(get_task_resp=other_owner)
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"fakepng", "image/png")},
        )
        assert resp.status_code == 404
        # Dispatch never called.
        pool.agent_gateway.dispatch_to_agent.assert_not_called()

    def test_no_vm_returns_409(self) -> None:
        no_vm = _GetTaskResp(task=_Task(vm_id=""))
        pool = _build_pool(get_task_resp=no_vm)
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"fakepng", "image/png")},
        )
        assert resp.status_code == 409
        pool.agent_gateway.dispatch_to_agent.assert_not_called()

    def test_agent_unavailable_returns_503(self) -> None:
        pool = _build_pool(
            dispatch_exc=GRPCError(
                GrpcStatus.FAILED_PRECONDITION, "no agent connected for vm_id=vm-1",
            ),
        )
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"fakepng", "image/png")},
        )
        assert resp.status_code == 503
        assert "no agent connected for vm_id=vm-1" in resp.json()["detail"]

    def test_an_agent_session_that_ended_before_answering_is_503(self) -> None:
        # agent-gateway answers ABORTED when the agent's session ended mid-call (a duplicate
        # dial evicted it, or the gateway tore it down) — "so the caller can retry", in its own
        # words. Through the gateway's table an unnamed status is a server fault (500, "asking
        # again repeats the failure"), which tells the person the opposite of the truth: the
        # agent is away, and trying again once it is back is exactly the remedy.
        pool = _build_pool(
            dispatch_exc=GRPCError(
                GrpcStatus.ABORTED, "agent session ended before response",
            ),
        )
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"fakepng", "image/png")},
        )
        assert resp.status_code == 503
        assert "agent session ended before response" in resp.json()["detail"]

    def test_agent_op_error_returns_502(self) -> None:
        pool = _build_pool(
            dispatch_resp=_ok_dispatch_resp(
                path="", stored_filename="", size_bytes=0,
                error="task directory does not exist: /nope",
            ),
        )
        app = _build_app(pool)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/tasks/11111111-1111-4111-8111-111111111111/attachments",
            files={"file": ("x.png", b"fakepng", "image/png")},
        )
        assert resp.status_code == 502
        assert "task directory does not exist" in resp.json()["detail"]


@pytest.mark.asyncio
class TestForwardPersistedTerminal:
    """The last-resort settle: what the socket does when the live stream said
    nothing terminal. It must speak ONLY for turns history says are over."""

    @staticmethod
    async def _run(messages: list[Any]) -> list[dict[str, Any]]:
        from api_gateway.routes import task_ws as mod

        pool = MagicMock()
        pool.state = AsyncMock()
        pool.state.get_turn_chat_rows = AsyncMock(
            return_value=MagicMock(messages=messages),
        )
        sent: list[dict[str, Any]] = []
        ws = MagicMock()
        ws.send_json = AsyncMock(side_effect=lambda frame: sent.append(frame))
        # Real interval only matters against a real race; keep the suite fast.
        with patch.object(mod, "_TERMINAL_LOOKUP_INTERVAL_SECONDS", 0.001):
            await mod._forward_persisted_terminal(  # noqa: SLF001
                pool, ws, "task-1", "user-1", "prompt-test",
            )
        return sent

    @pytest.mark.asyncio
    async def test_no_terminal_in_history_stays_quiet(self) -> None:
        """The turn really IS still running — inventing a terminal would kill a
        healthy in-flight turn in the UI."""
        assert await self._run([]) == []

    @pytest.mark.asyncio
    async def test_polls_until_the_terminal_row_lands(self) -> None:
        """The stream EOF and the terminal write RACE.

        With no agent connected the stream EOFs in milliseconds while the
        workflow is still on its way to writing the row, so a single read loses
        and the UI hangs anyway.
        """
        from api_gateway.routes import task_ws as mod

        row = MagicMock(
            prompt_request_id="prompt-test", kind="error",
            content="agent unreachable", payload_json='{"code": "dispatch_failed"}',
        )
        answers = [MagicMock(messages=[]), MagicMock(messages=[]), MagicMock(messages=[row])]
        pool = MagicMock()
        pool.state = AsyncMock()
        pool.state.get_turn_chat_rows = AsyncMock(side_effect=answers)
        sent: list[dict[str, Any]] = []
        ws = MagicMock()
        ws.send_json = AsyncMock(side_effect=lambda frame: sent.append(frame))
        with patch.object(mod, "_TERMINAL_LOOKUP_INTERVAL_SECONDS", 0.001):
            await mod._forward_persisted_terminal(  # noqa: SLF001
                pool, ws, "task-1", "user-1", "prompt-test",
            )
        assert pool.state.get_turn_chat_rows.await_count == 3
        assert sent and sent[0]["code"] == "dispatch_failed"

    @pytest.mark.asyncio
    async def test_asks_for_this_turn_not_for_a_window(self) -> None:
        """The scoping is the SERVER's job now, and the route has to ask for it.

        Reading the last 500 rows and picking this turn out of them was a
        search that worked only while a task stayed short — past that the
        terminal fell out of the window and the UI hung on "thinking" for a
        turn that had been over for hours.
        """
        from api_gateway.routes import task_ws as mod

        pool = MagicMock()
        pool.state = AsyncMock()
        pool.state.get_turn_chat_rows = AsyncMock(
            return_value=MagicMock(messages=[]),
        )
        ws = MagicMock()
        ws.send_json = AsyncMock()
        with patch.object(mod, "_TERMINAL_LOOKUP_INTERVAL_SECONDS", 0.001):
            await mod._forward_persisted_terminal(  # noqa: SLF001
                pool, ws, "task-1", "user-1", "prompt-test",
            )
        assert pool.state.get_turn_chat_rows.await_args is not None
        req = pool.state.get_turn_chat_rows.await_args.args[0]
        assert req.prompt_request_id == "prompt-test"
        assert req.task_id == "task-1"
        assert req.user_id == "user-1"

    @pytest.mark.asyncio
    async def test_replays_turn_complete_with_its_tokens(self) -> None:
        tokens = tokens_payload(TokenUsage(reported=True, models=[ModelTokens(model="m", output_tokens=9)]))
        row = MagicMock(
            prompt_request_id="prompt-test", kind="turn_complete", content="",
            payload_json=json.dumps({"session_id": "s9", "tokens": tokens, "duration_ms": 900}),
        )
        sent = await self._run([row])
        assert sent == [{
            "prompt_request_id": "prompt-test",
            "type": "turn_complete",
            "session_id": "s9",
            "tokens": tokens,
            "duration_ms": 900,
        }]

    @pytest.mark.asyncio
    async def test_state_service_failure_is_swallowed(self) -> None:
        from api_gateway.routes.task_ws import _forward_persisted_terminal

        pool = MagicMock()
        pool.state = AsyncMock()
        pool.state.get_turn_chat_rows = AsyncMock(side_effect=RuntimeError("down"))
        ws = MagicMock()
        ws.send_json = AsyncMock()
        # Best-effort: a state-service blip must not take the socket down.
        await _forward_persisted_terminal(
            pool, ws, "task-1", "user-1", "prompt-test",
        )
        ws.send_json.assert_not_awaited()


class _RefusesSockets(GatewayExtension):
    async def admit_socket(self) -> None:
        raise SocketRefused(4999, "refused by the extension")


class TestTheExtensionMayRefuseTheSocket:
    """The handler asks the gateway extension (ADR-230): HTTP middleware never sees a socket."""

    def test_a_refused_socket_is_told_why_and_never_resolves_the_task(self) -> None:
        pool = _build_pool()
        client = TestClient(_build_app(pool, extension=_RefusesSockets()))
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={_mint_token()}",
        ) as ws:
            assert ws.receive_json() == {"type": "error_auth", "message": "refused by the extension"}
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
        assert closed.value.code == 4999  # noqa: PLR2004 — the extension's own code
        pool.state.get_task.assert_not_awaited()

    def test_the_open_gateway_opens_the_socket(self) -> None:
        client = TestClient(_build_app(_build_pool(), extension=GatewayExtension()))
        with client.websocket_connect(
            f"/api/v1/ws/tasks/11111111-1111-4111-8111-111111111111?token={_mint_token()}",
        ) as ws:
            assert ws.receive_json() == {"type": "auth_ok"}


# Touch unused imports for ruff happy path.
_ = asyncio, json
