"""Closing the chat page must not end the turn that page started.

Measured defect (2026-11-09): a turn was cancelled exactly 120 s after the
browser left the chat for the project's Knowledge page, while it was still
writing tool results — `_TURN_WINDDOWN_GRACE_S` measured wall clock from the
socket close, not the turn's own work. These tests drive the REAL `handler`:
the socket ends right after the message, which is the incident's shape.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.chat_policy import ANALYST
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.permissions_client import ChatAccess
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.session_manager import BridgeSession, SessionManager

from tests.unit.test_claude_bridge.test_chat_turn_e2e import (
    _ANSWER_TURN,
    _default_chat_model,
    _FakeConversations,
    _FakeRunner,
    _until,
)

PROJECT = "p1"
CONVERSATION = "c1"
_TURN_END = {
    "type": "turn_complete", "session_id": "cs1", "duration_ms": 12,
    "usage": {"models": [], "reported": False},
}


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch: pytest.MonkeyPatch) -> None:
    """No network: the geo gate answers ALLOWED and its switch stays on."""
    async def _ok(**_kw: Any) -> Any:  # noqa: ANN401
        return type("_Geo", (), {"allowed": True, "reason": ""})()
    monkeypatch.setattr("claude_bridge.main.check_region", _ok)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)


class _BlockingRunner(_FakeRunner):
    """A turn that is still working when the page goes away.

    Emits a tool start, then blocks on a gate the test opens when it chooses.
    `cancel()` opens that gate too — a real CLI stops on the interrupt, so a
    superseded turn must end promptly rather than hit the hard-cancel grace.
    """

    def __init__(self) -> None:
        super().__init__([
            {"type": "session_started", "session_id": "cs1", "model": "sonnet"},
            {"type": "tool_start", "tool": "Bash", "input": {}, "tool_use_id": "t1"},
        ])
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.finished = asyncio.Event()
        self.detach_calls = 0

    async def run_turn(self, **kwargs: Any) -> Any:  # noqa: ANN401
        for event in self._events:
            yield event
            self.started.set()
        await self.gate.wait()
        yield {"type": "tool_result", "content": "done", "is_error": False, "tool_use_id": "t1"}
        yield _TURN_END
        self.finished.set()

    async def cancel(self) -> None:
        await super().cancel()
        self.gate.set()

    def detach_questions(self) -> int:
        self.detach_calls += 1
        return super().detach_questions()


class _QuestionAfterCloseRunner(_BlockingRunner):
    """Blocks, then raises a question AFTER the socket is gone."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = asyncio.Event()

    async def run_turn(self, **kwargs: Any) -> Any:  # noqa: ANN401
        for event in self._events:
            yield event
            self.started.set()
        yield {
            "type": "question_raised", "question_id": "q1",
            "question": json.dumps(
                {"kind": "question", "questions": [{"question": "Which?", "options": ["gateway", "rag"]}]},
            ),
        }
        self.asked.set()
        answer = await self.question_router.await_answer(question_id="q1")
        yield {"type": "text_delta", "text": f"[chose:{answer}]"}
        yield _TURN_END
        self.finished.set()


class _ChatSocket:
    """The browser side: one auth frame, then the frames it sends, then gone."""

    def __init__(self, token: str, frames: list[str]) -> None:
        self.remote_address = ("10.0.0.7", 50000)
        self.request = None
        self._auth = json.dumps({"type": "auth", "token": token, "project_id": PROJECT})
        self._frames = list(frames)
        self.sent: list[dict[str, Any]] = []

    async def recv(self) -> str:
        return self._auth

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    def __aiter__(self) -> _ChatSocket:
        return self

    async def __anext__(self) -> str:
        if not self._frames:
            raise StopAsyncIteration
        return self._frames.pop(0)


class _AllowEdit:
    async def chat_access(self, *_args: Any, **_kwargs: Any) -> ChatAccess:  # noqa: ANN401
        return ChatAccess(view=True, edit=True, profile=ANALYST)

    async def aclose(self) -> None:
        return None


class _Resolver:
    async def resolve(self, project_id: str, user_token: str = "") -> ResolvedProject:  # noqa: ARG002
        return ResolvedProject(
            project_id=project_id, project_name="proj", project_path="/tmp/proj",
            owner_id="u1",
        )


class _NoFriends:
    async def resolve(self, _project_id: str, _token: str) -> tuple[()]:
        return ()


class _CountingRunner(_FakeRunner):
    """Runner double that records what `unregister` did to its questions."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        super().__init__(events)
        self.resolve_calls = 0

    def resolve_pending_questions(self, answer: str = "") -> int:
        self.resolve_calls += 1
        return super().resolve_pending_questions(answer)


class _Harness:
    def __init__(self) -> None:
        self.convos = _FakeConversations()
        self.server = BridgeServer(BridgeSettings(
            claude_token_autorefresh_enabled=False,
            jwt_secret="test-secret-at-least-32-bytes-long-xxxxx",
            wal_path=":memory:",
        ))
        self.server._permissions = _AllowEdit()  # type: ignore[assignment]  # noqa: SLF001
        self.server._resolve_chat_model = _default_chat_model  # type: ignore[method-assign]  # noqa: SLF001
        self.server._resolver = _Resolver()  # type: ignore[assignment]  # noqa: SLF001
        self.server._friends = _NoFriends()  # type: ignore[assignment]  # noqa: SLF001
        self.server._conversations = self.convos  # type: ignore[assignment]  # noqa: SLF001
        self.server._outbox_writer._base_backoff = 0.0  # noqa: SLF001
        self.server._outbox_writer._max_backoff = 0.0  # noqa: SLF001
        self.unregistered: list[str] = []
        self.by_runner: dict[int, BridgeSession] = {}
        self.pending: list[BridgeSession] = []
        self._wire_registration()

    def _wire_registration(self) -> None:
        """Stand in for `register`: install the test's session under the ws_id."""
        async def _register(ws_id: str, *_args: Any, **_kwargs: Any) -> BridgeSession:  # noqa: ANN401
            session = self.pending.pop(0)
            session.session_id = ws_id
            self.server._session_manager._sessions[ws_id] = session  # noqa: SLF001
            return session

        async def _unregister(ws_id: str, **_kwargs: Any) -> None:
            self.unregistered.append(ws_id)
            self.server._session_manager._sessions.pop(ws_id, None)  # noqa: SLF001

        self.server._session_manager.register = _register  # type: ignore[method-assign]  # noqa: SLF001
        self.server._session_manager.unregister = _unregister  # type: ignore[method-assign]  # noqa: SLF001

    def session_for(self, runner: _FakeRunner) -> BridgeSession:
        session = BridgeSession(
            session_id="placeholder",
            auth=AuthInfo(user_id="u1", email="u@e.test"),
            project=ResolvedProject(
                project_id=PROJECT, project_name="proj", project_path="/tmp/proj",
                owner_id="u1",
            ),
            runner=runner,  # type: ignore[arg-type]
        )
        self.by_runner[id(runner)] = session
        self.pending.append(session)
        return session

    def socket(self, frames: list[dict[str, Any]]) -> _ChatSocket:
        token = self.server._mint_persistence_token("u1", company_id="co-1", role="user")  # noqa: SLF001
        return _ChatSocket(token, [json.dumps(f) for f in frames])

    async def drain(self) -> None:
        for _ in range(200):
            if await self.server._outbox.count() == 0:  # noqa: SLF001
                return
            await self.server._outbox_writer._drain_once()  # noqa: SLF001


def _message(conversation: str = CONVERSATION) -> dict[str, Any]:
    return {
        "type": "user_message", "content": "2+2", "conversation_id": conversation,
        "token": "tok",
    }


async def _open(
    h: _Harness, runner: _FakeRunner, frames: list[dict[str, Any]],
) -> tuple[_ChatSocket, asyncio.Task[None]]:
    h.session_for(runner)
    socket = h.socket(frames)
    task = asyncio.create_task(h.server.handler(cast("Any", socket)))
    return socket, task


@pytest.mark.asyncio
async def test_a_running_turn_survives_the_socket_that_started_it() -> None:
    """The incident: the page goes away mid-turn. The handler must return at
    once and leave the turn running — not wait 120 s and cancel it."""
    h = _Harness()
    runner = _BlockingRunner()
    _socket, handled = await _open(h, runner, [_message()])
    await _until(lambda: runner.started.is_set(), "the turn started")

    await _until(lambda: handled.done(), "the handler returned after the socket closed")

    assert runner.cancel_calls == 0, "the turn was cancelled for leaving the page"
    assert runner.detach_calls == 0, "questions must stay answerable for a returning tab"
    session = h.by_runner[id(runner)]
    assert h.server._session_manager.get(session.session_id) is session  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_detached_turn_finishes_and_persists_turn_complete() -> None:
    h = _Harness()
    runner = _BlockingRunner()
    _socket, handled = await _open(h, runner, [_message()])
    await _until(lambda: runner.started.is_set(), "the turn started")
    await _until(lambda: handled.done(), "the handler returned after the socket closed")

    runner.gate.set()
    await _until(lambda: runner.finished.is_set(), "the turn finished")
    await h.drain()

    assert "turn_complete" in h.convos.kinds(), h.convos.rows
    assert "error" not in h.convos.kinds(), h.convos.rows


@pytest.mark.asyncio
async def test_a_detached_turn_releases_its_session_only_when_it_ends() -> None:
    h = _Harness()
    runner = _BlockingRunner()
    _socket, handled = await _open(h, runner, [_message()])
    await _until(lambda: runner.started.is_set(), "the turn started")
    await _until(lambda: handled.done(), "the handler returned after the socket closed")

    session = h.by_runner[id(runner)]
    assert session.session_id not in h.unregistered, "the session was released with the socket"

    runner.gate.set()
    await _until(lambda: session.session_id in h.unregistered, "the session released after the turn")
    assert h.server._session_manager.get(session.session_id) is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_question_raised_after_the_close_is_answerable_from_a_new_socket() -> None:
    """The model asks for a decision while the person is away — the question must
    wait for them, not be answered empty on their behalf."""
    h = _Harness()
    runner = _QuestionAfterCloseRunner()
    _socket, handled = await _open(h, runner, [_message()])
    await _until(lambda: runner.started.is_set(), "the turn started")
    await _until(lambda: handled.done(), "the handler returned after the socket closed")
    await _until(lambda: runner.asked.is_set(), "the question was raised")

    answerer = h.session_for(_FakeRunner(_ANSWER_TURN))
    await h.server._handle_answer_question(  # noqa: SLF001
        answerer,
        cast("Any", {"type": "answer_question", "question_id": "q1", "answer": "gateway"}),
    )
    await _until(lambda: runner.finished.is_set(), "the turn finished")
    await h.drain()

    assert "chose:gateway" in h.convos.assistant_text(), h.convos.rows


@pytest.mark.asyncio
async def test_the_idle_sweep_skips_a_running_turn() -> None:
    """A turn that is working has no inbound frames — the sweep must not read
    that silence as an abandoned session and kill the runner."""
    manager = SessionManager(BridgeSettings(
        claude_token_autorefresh_enabled=False,
        jwt_secret="test-secret-at-least-32-bytes-long-xxxxx",
        wal_path=":memory:",
        session_idle_timeout_minutes=1,
    ))
    runner = _BlockingRunner()
    session = BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(project_id=PROJECT, project_name="proj", project_path="/tmp/proj"),
        runner=runner,  # type: ignore[arg-type]
    )
    session.last_activity -= 3600
    manager._sessions["s1"] = session  # noqa: SLF001
    manager.set_live_turn_predicate(lambda s: s is session)

    assert await manager.cleanup_stale() == 0
    assert manager.get("s1") is session


@pytest.mark.asyncio
async def test_the_idle_sweep_still_takes_an_abandoned_parked_turn() -> None:
    """A turn parked on a question has no watchdog of its own — the sweep is its
    only bound, so it must NOT be skipped."""
    manager = SessionManager(BridgeSettings(
        claude_token_autorefresh_enabled=False,
        jwt_secret="test-secret-at-least-32-bytes-long-xxxxx",
        wal_path=":memory:",
        session_idle_timeout_minutes=1,
    ))
    runner = _CountingRunner(_ANSWER_TURN)
    session = BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(project_id=PROJECT, project_name="proj", project_path="/tmp/proj"),
        runner=runner,  # type: ignore[arg-type]
    )
    session.last_activity -= 3600
    manager._sessions["s1"] = session  # noqa: SLF001
    manager.set_live_turn_predicate(lambda _s: False)  # parked: not a working turn

    assert await manager.cleanup_stale() == 1
    assert manager.get("s1") is None
    assert runner.resolve_calls >= 1, "a parked turn must be unblocked before the cancel"
