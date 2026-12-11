"""End-to-end tests for an AI Chat (bridge) TURN through `BridgeServer`.

Drives the real `_handle_user_message` → `_run_claude_and_stream` →
incremental persistence path AND the Phase B control-protocol question
round-trip. The mocks are ONLY the genuine external boundaries — and these tests
deliberately make each of those boundaries FAIL in every way it can:

  * the claude subprocess  → `_FakeRunner` (scripted events; can raise
    mid-stream, yield nothing, emit error events, ask N questions, fail
    answer routing),
  * the UI WebSocket       → `_FakeWs` (can close, or raise a non-close error),
  * the persistence client → `_FakeConversations` (load/append/batch can each
    raise — 401, 500, timeout, connection drop …).

The point (per the user's ask + the convention "Write e2e edge-case tests for
every substantial change"): every rare/odd state and every external failure is
exercised here, deterministically, so we catch them in tests — not in prod.
"""
from __future__ import annotations

import asyncio
import getpass
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.chat_policy import ANALYST
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.permissions_client import ChatAccess
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.question_router import QuestionRouter
from claude_bridge.session_manager import BridgeSession
from websockets.exceptions import ConnectionClosed

from tests.waiting import wait_until


@pytest.fixture(autouse=True)
def _allow_region(monkeypatch: pytest.MonkeyPatch) -> None:
    """Geo gate is an external HTTP call — pin it to ALLOWED so the suite is
    hermetic (no network) and deterministic. Its own failure path is covered
    separately below."""
    async def _ok(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(allowed=True, reason="")
    monkeypatch.setattr("claude_bridge.main.check_region", _ok)
    # Whether the gate RUNS is now derived from ANTHROPIC_BASE_URL, so a
    # developer or CI box that exports one would silently switch it off for
    # the whole suite. Pin the default (unset = Anthropic = gated) here, and
    # let the one test about the other regime set it explicitly.
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)


# --------------------------------------------------------------------------- #
# Fakes — the only mocked boundaries, each able to fail on demand              #
# --------------------------------------------------------------------------- #


class _FakeRunner:
    """Interactive chat runner fake.

    Scripts an event stream and, optionally:
      * ``questions`` — raises each (qid, payload) as a real ``question_raised``
        and BLOCKS on a real QuestionRouter until answered (the control-protocol
        round-trip),
      * ``tail`` — events emitted after the last question is answered,
      * ``raise_after`` — raise RuntimeError after N yielded events (subprocess
        dies mid-stream),
      * ``answer_error`` — ``answer_question`` raises (routing failure).
    """

    def __init__(
        self,
        events: list[dict[str, Any]],
        *,
        questions: list[tuple[str, list[dict[str, Any]]]] | None = None,
        tail: list[dict[str, Any]] | None = None,
        raise_after: int | None = None,
        answer_error: Exception | None = None,
    ) -> None:
        self._events = events
        self._questions = questions or []
        self._tail = tail or []
        self._raise_after = raise_after
        self._answer_error = answer_error
        self.interactive = True
        self.is_running = False
        self.cancel_calls = 0
        self.question_router = QuestionRouter()
        self.last_stderr = ""

    async def run_turn(self, **_kwargs: Any) -> Any:  # noqa: ANN401
        for n, e in enumerate(self._events, start=1):
            yield e
            if self._raise_after is not None and n >= self._raise_after:
                msg = "subprocess died mid-stream"
                raise RuntimeError(msg)
        for qid, payload in self._questions:
            yield {
                "type": "question_raised",
                "question_id": qid,
                "question": json.dumps({"kind": "question", "questions": payload}),
            }
            answer = await self.question_router.await_answer(question_id=qid)
            yield {"type": "text_delta", "text": f"[chose:{answer}]"}
        for t in self._tail:
            yield t

    async def answer_question(self, question_id: str, answer: str) -> None:
        if self._answer_error is not None:
            raise self._answer_error
        self.question_router.answer(question_id=question_id, answer=answer)

    def resolve_pending_questions(self, answer: str = "") -> int:
        return self.question_router.resolve_pending(answer)

    def detach_questions(self) -> int:
        return self.question_router.detach()

    async def interject(self, content: str, message_id: str = "") -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None:
        self.cancel_calls += 1
        self.question_router.resolve_pending("")


class _FakeWs:
    """Captures sent frames. Raises on the Nth send: ``ConnectionClosed`` by
    default, or ``raise_with`` for a non-close failure (the broadened catch)."""

    def __init__(
        self, close_after: int | None = None, *, raise_with: Exception | None = None,
    ) -> None:
        self.sent: list[str] = []
        self._close_after = close_after
        self._raise_with = raise_with

    async def send(self, data: str) -> None:
        if self._close_after is not None and len(self.sent) >= self._close_after:
            raise self._raise_with or ConnectionClosed(None, None)
        self.sent.append(data)

    def frames(self) -> list[dict[str, Any]]:
        return [json.loads(s) for s in self.sent]

    def codes(self) -> list[str]:
        return [f["code"] for f in self.frames() if "code" in f]


class _FakeConversations:
    """Records persisted rows. Each boundary call can be made to FAIL:
    ``list_error`` (transcript load), ``append_error`` (user-message / error-row
    persist), ``batch_error`` (assistant-turn persist)."""

    def __init__(
        self,
        transcript: list[dict[str, Any]] | None = None,
        *,
        list_error: Exception | None = None,
        append_error: Exception | None = None,
        batch_error: Exception | None = None,
    ) -> None:
        self._transcript = transcript or []
        self._list_error = list_error
        self._append_error = append_error
        self._batch_error = batch_error
        self.appended: list[dict[str, Any]] = []
        self.batches: list[list[dict[str, Any]]] = []

    async def list_messages(self, _cid: str, _tok: str) -> list[dict[str, Any]]:
        if self._list_error is not None:
            raise self._list_error
        return list(self._transcript)

    async def append_message(self, _cid: str, _tok: str, **row: Any) -> None:  # noqa: ANN401
        if self._append_error is not None:
            raise self._append_error
        self.appended.append(row)

    async def append_messages_batch(
        self, _cid: str, _tok: str, rows: list[dict[str, Any]],
    ) -> None:
        if self._batch_error is not None:
            raise self._batch_error
        self.batches.append(rows)

    async def aclose(self) -> None:
        return None

    @property
    def rows(self) -> list[dict[str, Any]]:
        out = list(self.appended)
        for b in self.batches:
            out.extend(b)
        return out

    def kinds(self) -> list[Any]:
        return [r.get("kind") for r in self.rows]

    def assistant_text(self) -> str:
        return "".join(
            r.get("content", "") for r in self.rows if r.get("kind") == "assistant_text"
        )


_DEAD_SIGNIN_STREAM = (
    Path(__file__).parent / "fixtures" / "claude_2_1_276_dead_signin.jsonl"
)


class _DeadSigninProc:
    """A ``claude`` process that has printed its stream and now waits on stdin."""

    def __init__(
        self, stdout: asyncio.StreamReader, stderr: asyncio.StreamReader,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.stdin = _NullStdin()
        self.returncode: int | None = None

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9

    def terminate(self) -> None:
        self.returncode = -15


class _NullStdin:
    def write(self, _data: bytes) -> None:
        return None

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


class _MayChat:
    """The caller may read and write this chat (ADR-120) — the precondition every turn here
    assumes. The refusals are pinned in ``test_chat_access.py``."""

    async def chat_access(self, *_args: Any, **_kwargs: Any) -> ChatAccess:  # noqa: ANN401
        return ChatAccess(view=True, edit=True, profile=ANALYST)

    async def aclose(self) -> None:
        return None


async def _default_chat_model(project_id: str, user_token: str) -> str:
    """Pin the per-turn model read.

    The real one asks the gateway for the project's settings and reads THIS host's
    CLI configuration (ADR-207) — two external boundaries. Pinned here so the suite
    is hermetic and every turn runs a known model. The read itself is covered by its
    own tests (``test_the_chat_runs_the_projects_model``).
    """
    del project_id, user_token
    return "claude-sonnet-5"


def _server(convos: _FakeConversations | None = None) -> BridgeServer:
    server = BridgeServer(BridgeSettings(
        claude_token_autorefresh_enabled=False,
        jwt_secret="test-secret-at-least-32-bytes-long-xxxxx",
        wal_path=":memory:",  # isolated, off-disk outbox
    ))
    server._permissions = _MayChat()  # type: ignore[assignment]  # noqa: SLF001
    server._resolve_chat_model = _default_chat_model  # type: ignore[method-assign]  # noqa: SLF001
    # No real sleeps in tests: a transient delivery failure retries instantly.
    server._outbox_writer._base_backoff = 0.0  # noqa: SLF001
    server._outbox_writer._max_backoff = 0.0  # noqa: SLF001
    if convos is not None:
        server._conversations = convos  # type: ignore[assignment]  # noqa: SLF001
    return server


def _session(runner: _FakeRunner) -> BridgeSession:
    return BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
        runner=runner,  # type: ignore[arg-type]
    )


_ANSWER_TURN = [
    {"type": "session_started", "session_id": "cs1", "model": "sonnet"},
    {"type": "text_delta", "text": "4"},
    {"type": "turn_complete", "session_id": "cs1", "duration_ms": 10, "usage": {"models": [], "reported": False}},
]
_Q = ("q1", [{"question": "Which service?", "options": ["gateway", "rag"]}])
_Q_TAIL = [
    {"type": "turn_complete", "session_id": "cs1", "duration_ms": 20, "usage": {"models": [], "reported": False}},
]


async def _drain(server: BridgeServer, *, max_rounds: int = 200) -> None:
    """Run the durable-outbox writer until empty (delivers to _conversations).

    Bounded so a persistently-failing delivery (a failure-injection test) returns
    instead of looping forever — the rows then stay durably queued, which is the
    contract under test.
    """
    for _ in range(max_rounds):
        if await server._outbox.count() == 0:  # noqa: SLF001
            return
        await server._outbox_writer._drain_once()  # noqa: SLF001


async def _run(server: BridgeServer, ws: _FakeWs, session: BridgeSession) -> None:
    await server._handle_user_message(  # noqa: SLF001
        cast("Any", ws), session,
        cast("Any", {"content": "2+2", "conversation_id": "c1", "token": "tok"}),
    )
    # Deliver the durably-enqueued rows so assertions on _conversations hold.
    await _drain(server)


#: Every wall-clock bound in this module is a HANG guard, never a latency assertion — nothing here
#: measures how fast anything is. It was 1.0 s, plenty on an idle box and not always enough inside a
#: full run on a loaded one: `_until` failed so once (fixed first), and 2026-10-15 a turn's own 1.0 s
#: wait failed the release gate's four-worker run while the file passed alone three times in a row.
#: A gate that fails for reasons unrelated to the code is a gate people learn to re-run instead of
#: read, so one bound, generous enough that only a real hang reaches it, serves every wait here.
HANG_GUARD_S = 10.0


async def _until(pred: Callable[[], bool], what: str) -> None:
    """Wait for a condition until `HANG_GUARD_S` says it hangs."""
    await wait_until(pred, what, budget_s=HANG_GUARD_S)


def _question_count(ws: _FakeWs) -> int:
    return sum(1 for f in ws.frames() if f.get("type") == "question_raised")


# --------------------------------------------------------------------------- #
# Happy path + the original socket-drop persistence bugs                      #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_normal_turn_streams_and_persists() -> None:
    convos = _FakeConversations()
    ws = _FakeWs()
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert convos.assistant_text() == "4"
    assert "user_message" in convos.kinds()
    assert "turn_complete" in convos.kinds()
    assert len(ws.sent) >= 2


@pytest.mark.asyncio
async def test_ws_drop_mid_stream_still_persists_the_answer() -> None:
    convos = _FakeConversations()
    ws = _FakeWs(close_after=1)  # dies after session_started, before the answer
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert convos.assistant_text() == "4", f"answer LOST on mid-stream drop: {convos.rows}"
    assert "turn_complete" in convos.kinds()


@pytest.mark.asyncio
async def test_ws_drop_before_any_frame_still_persists() -> None:
    convos = _FakeConversations()
    ws = _FakeWs(close_after=0)
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert convos.assistant_text() == "4"
    assert ws.sent == []


@pytest.mark.asyncio
async def test_ws_send_non_close_error_still_persists() -> None:
    """A send failure that is NOT ConnectionClosed (an unexpected socket error /
    a one-frame serialization fault) must also be treated as a dead sink — the
    turn finishes and persists rather than aborting."""
    convos = _FakeConversations()
    ws = _FakeWs(close_after=1, raise_with=RuntimeError("unexpected send error"))
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert convos.assistant_text() == "4"
    assert "turn_complete" in convos.kinds()


# --------------------------------------------------------------------------- #
# Persistence (api-gateway) external failures                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_gateway_append_down_queues_durably_without_warning() -> None:
    """A gateway append failure no longer loses data or scares the user: rows are
    durably enqueued and the writer keeps retrying. With the outbox the user
    message persist (a local enqueue) succeeds, so NO `history_unsaved` warning —
    and nothing is lost even though delivery keeps failing."""
    convos = _FakeConversations(append_error=RuntimeError("503 Service Unavailable"))
    ws = _FakeWs()
    server = _server(convos)
    await _run(server, ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert any(f.get("type") == "text_delta" for f in ws.frames())  # streamed live
    assert "history_unsaved" not in ws.codes()  # durable → no scare
    assert convos.rows == []  # delivery kept failing …
    assert await server._outbox.count() > 0  # … but the rows are safe, not lost


@pytest.mark.asyncio
async def test_transcript_load_failure_warns_but_runs() -> None:
    """list_messages raises (gateway 500): replay loses prior context, the UI is
    warned (load is a live read, not durable), but the turn still runs and the
    assistant side persists (delivered once the gateway is reachable)."""
    convos = _FakeConversations(list_error=RuntimeError("500 Server Error"))
    ws = _FakeWs()
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert "history_unsaved" in ws.codes()
    assert convos.assistant_text() == "4"  # assistant turn still persisted


@pytest.mark.asyncio
async def test_assistant_delivery_failure_keeps_rows_durably_queued() -> None:
    """Delivery of the assistant rows fails (gateway down): the answer already
    streamed to the UI live, and the rows stay durably queued (retried) rather
    than silently dropped — the core 'no silent loss' guarantee."""
    convos = _FakeConversations(append_error=RuntimeError("503 Service Unavailable"))
    ws = _FakeWs()
    server = _server(convos)
    await _run(server, ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert any(f.get("type") == "text_delta" for f in ws.frames())  # streamed live
    assert convos.rows == []  # not delivered yet …
    assert await server._outbox.count() > 0  # … durably queued, not lost


@pytest.mark.asyncio
async def test_all_persistence_down_still_streams_and_loses_nothing() -> None:
    """Gateway fully down: the chat degrades to 'live works, save deferred'. The
    reply never breaks; load is warned (live read); every row is durably queued
    and nothing is lost."""
    convos = _FakeConversations(
        list_error=RuntimeError("down"),
        append_error=RuntimeError("down"),
        batch_error=RuntimeError("down"),
    )
    ws = _FakeWs()
    server = _server(convos)
    await _run(server, ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert any(f.get("type") == "text_delta" for f in ws.frames())  # streamed
    assert "history_unsaved" in ws.codes()  # the LOAD failed (live read)
    assert convos.rows == []  # delivery down …
    assert await server._outbox.count() > 0  # … but durably queued, not lost


# --------------------------------------------------------------------------- #
# Claude subprocess external failures                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_runner_raises_mid_stream_sends_process_failed_and_error_row() -> None:
    """The subprocess dies mid-stream: the turn surfaces `process_failed` and
    records an error row so history reflects the failed turn."""
    convos = _FakeConversations()
    ws = _FakeWs()
    runner = _FakeRunner(
        [{"type": "session_started", "session_id": "cs1", "model": "sonnet"},
         {"type": "text_delta", "text": "par"}],
        raise_after=2,
    )
    await _run(_server(convos), ws, _session(runner))
    assert "process_failed" in ws.codes()
    assert "error" in convos.kinds()


@pytest.mark.asyncio
async def test_runner_no_output_sends_no_output_error() -> None:
    """The subprocess exits with ZERO events: `no_output` error + an error row."""
    convos = _FakeConversations()
    ws = _FakeWs()
    await _run(_server(convos), ws, _session(_FakeRunner([])))
    assert "no_output" in ws.codes()
    assert "error" in convos.kinds()


@pytest.mark.asyncio
async def test_runner_error_event_is_streamed() -> None:
    """An `error` event from the runner (rate limit / auth) reaches the UI."""
    convos = _FakeConversations()
    ws = _FakeWs()
    runner = _FakeRunner([
        {"type": "session_started", "session_id": "cs1", "model": "sonnet"},
        {"type": "text_delta", "text": "hi"},
        {"type": "error", "message": "rate limited", "code": "rate_limit"},
        {"type": "turn_complete", "session_id": "cs1", "duration_ms": 1, "usage": {"models": [], "reported": False}},
    ])
    await _run(_server(convos), ws, _session(runner))
    assert any(
        f.get("type") == "error" and f.get("code") == "rate_limit" for f in ws.frames()
    )


@pytest.mark.asyncio
async def test_an_error_the_turn_already_reported_is_its_terminal() -> None:
    """A turn that failed WITH a reason must not be re-reported as having no output.

    Prod 2026-09-18: after the real error reached the socket, the no-output branch
    sent a second, generic ``no_output`` error ("check `claude --version`") and
    persisted ONLY that one — so the UI showed the guess, and a reload showed the
    guess too. The reason the turn produced is what the terminal row must carry."""
    convos = _FakeConversations()
    ws = _FakeWs()
    reason = "Claude was terminated: no output for 300s. Try again."
    runner = _FakeRunner([
        {"type": "session_started", "session_id": "cs1", "model": "sonnet"},
        {"type": "error", "message": reason, "code": "stdout_timeout"},
    ])
    await _run(_server(convos), ws, _session(runner))
    assert ws.codes() == ["stdout_timeout"], ws.frames()
    terminal = [r for r in convos.rows if r.get("kind") == "error"]
    assert [r.get("content") for r in terminal] == [reason]


@pytest.mark.asyncio
async def test_a_dead_signin_is_reported_once_with_its_cause_and_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The whole AI Chat road with the REAL runner; only the subprocess is faked,
    and it replays what claude 2.1.276 actually printed with a dead sign-in.

    The credentials file has the shape the CLI leaves after a refused refresh
    (both tokens empty, expiresAt 0) — prod's file on 2026-09-18. The person must
    get ONE error, fast, that says what failed (the CLI's words), why (the sign-in
    this server runs claude with is gone) and who does what (an administrator signs
    in again as the service user) — and a reload must show the same text."""
    creds = tmp_path / ".credentials.json"
    creds.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "", "refreshToken": "", "expiresAt": 0,
        "scopes": ["user:inference"], "subscriptionType": "team",
    }}))
    settings = BridgeSettings(
        claude_credentials_path=str(creds),
        mcp_config_root=str(tmp_path / "mcp"),
    )

    async def read_only(_tool: str, _inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    runner = ClaudeCodeRunner(
        settings, question_router=QuestionRouter(), permission_decider=read_only,
    )
    stdout = asyncio.StreamReader()
    stderr = asyncio.StreamReader()
    stderr.feed_eof()
    for line in _DEAD_SIGNIN_STREAM.read_text().splitlines():
        stdout.feed_data((line + "\n").encode("utf-8"))

    async def _fake_exec(*_a: Any, **_k: Any) -> _DeadSigninProc:
        return _DeadSigninProc(stdout, stderr)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    convos = _FakeConversations()
    ws = _FakeWs()
    await asyncio.wait_for(
        _run(_server(convos), ws, _session(cast("Any", runner))), timeout=HANG_GUARD_S,
    )

    errors = [f for f in ws.frames() if f.get("type") == "error"]
    assert len(errors) == 1, ws.frames()
    message = errors[0]["message"]
    assert message.startswith(
        "Failed to authenticate: OAuth session expired and could not be refreshed",
    )
    assert "Root cause:" in message
    assert "Next step:" in message
    assert f"sudo -u {getpass.getuser()} -H claude auth login" in message
    assert "no_output" not in ws.codes()
    terminal = [r for r in convos.rows if r.get("kind") == "error"]
    assert [r.get("content") for r in terminal] == [message]


@pytest.mark.asyncio
async def test_crash_and_error_row_persist_also_fails_is_graceful() -> None:
    """Double failure: the subprocess dies AND persisting the error row also
    fails. The handler must still not raise (best-effort all the way down)."""
    convos = _FakeConversations(append_error=RuntimeError("gateway down"))
    ws = _FakeWs()
    runner = _FakeRunner(
        [{"type": "session_started", "session_id": "cs1"}], raise_after=1,
    )
    await _run(_server(convos), ws, _session(runner))  # must not raise
    assert "process_failed" in ws.codes()


# --------------------------------------------------------------------------- #
# Control-protocol question round-trip + rare states                          #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_question_roundtrip_streams_then_continues_after_answer() -> None:
    convos = _FakeConversations()
    ws = _FakeWs()
    session = _session(_FakeRunner(
        [{"type": "session_started", "session_id": "cs1", "model": "sonnet"}],
        questions=[_Q], tail=_Q_TAIL,
    ))
    turn = asyncio.create_task(_run(_server(convos), ws, session))
    await _until(lambda: _question_count(ws) >= 1, "a question frame on the socket")
    assert not turn.done(), "turn finished without waiting for the human answer"
    await session.runner.answer_question("q1", "gateway")  # type: ignore[attr-defined]
    await asyncio.wait_for(turn, timeout=HANG_GUARD_S)
    assert "[chose:gateway]" in convos.assistant_text()
    assert "turn_complete" in convos.kinds()


@pytest.mark.asyncio
async def test_two_sequential_questions_both_answered() -> None:
    """The model asks TWO questions in one turn; both round-trips must work and
    the turn completes with both answers folded in."""
    convos = _FakeConversations()
    ws = _FakeWs()
    q2 = ("q2", [{"question": "Which DB?", "options": ["pg", "sqlite"]}])
    server = _server(convos)
    session = _session(_FakeRunner(
        [{"type": "session_started", "session_id": "cs1", "model": "sonnet"}],
        questions=[_Q, q2], tail=_Q_TAIL,
    ))
    turn = asyncio.create_task(_run(server, ws, session))

    await _until(lambda: _question_count(ws) >= 1, "a question frame on the socket")
    await server._handle_answer_question(  # noqa: SLF001
        session, cast("Any", {"type": "answer_question", "question_id": "q1", "answer": "gateway"}),
    )
    await _until(lambda: _question_count(ws) >= 2, "a second question frame on the socket")
    await server._handle_answer_question(  # noqa: SLF001
        session, cast("Any", {"type": "answer_question", "question_id": "q2", "answer": "pg"}),
    )
    await asyncio.wait_for(turn, timeout=HANG_GUARD_S)

    text = convos.assistant_text()
    assert "[chose:gateway]" in text
    assert "[chose:pg]" in text


@pytest.mark.asyncio
async def test_stale_answer_for_unknown_question_is_ignored() -> None:
    """An answer for a question_id that isn't pending (UI race / double-send) is
    a silent no-op; the real question still parks and resolves normally."""
    convos = _FakeConversations()
    ws = _FakeWs()
    server = _server(convos)
    session = _session(_FakeRunner(
        [{"type": "session_started", "session_id": "cs1"}], questions=[_Q], tail=_Q_TAIL,
    ))
    turn = asyncio.create_task(_run(server, ws, session))
    await _until(lambda: _question_count(ws) >= 1, "a question frame on the socket")

    # Stale id → ignored; the turn is still parked.
    await server._handle_answer_question(  # noqa: SLF001
        session, cast("Any", {"type": "answer_question", "question_id": "ghost", "answer": "x"}),
    )
    assert not turn.done()

    await server._handle_answer_question(  # noqa: SLF001
        session, cast("Any", {"type": "answer_question", "question_id": "q1", "answer": "gateway"}),
    )
    await asyncio.wait_for(turn, timeout=HANG_GUARD_S)
    assert "[chose:gateway]" in convos.assistant_text()


@pytest.mark.asyncio
async def test_late_answer_after_turn_complete_is_noop() -> None:
    """An answer that arrives after the turn already finished is harmlessly
    dropped by the router (it never matches a pending future)."""
    convos = _FakeConversations()
    server = _server(convos)
    session = _session(_FakeRunner(_ANSWER_TURN))
    await _run(server, _FakeWs(), session)  # turn completes
    # Late envelope — must not raise.
    await server._handle_answer_question(  # noqa: SLF001
        session, cast("Any", {"type": "answer_question", "question_id": "q1", "answer": "x"}),
    )


@pytest.mark.asyncio
async def test_answer_question_runner_error_is_swallowed() -> None:
    """If routing the answer raises (router bug / torn-down session), the handler
    logs and returns — a chat answer must never crash the connection."""
    server = _server(_FakeConversations())
    session = _session(_FakeRunner([], answer_error=RuntimeError("router boom")))
    await server._handle_answer_question(  # noqa: SLF001 — must not raise
        session, cast("Any", {"type": "answer_question", "question_id": "q1", "answer": "x"}),
    )


@pytest.mark.asyncio
async def test_stopping_a_parked_turn_unblocks_its_question_and_stops_it() -> None:
    """A turn parked on a question and stopped from outside (here: the bridge
    shutting down) has its question resolved first, so it unwinds instead of
    waiting on a person who will not answer. A NEW MESSAGE no longer stops a turn
    (owner decision 2026-11-10) — see `test_a_message_while_the_turn_runs.py`."""
    convos = _FakeConversations()
    ws = _FakeWs()
    server = _server(convos)
    runner = _FakeRunner(
        [{"type": "session_started", "session_id": "cs1"}], questions=[_Q], tail=_Q_TAIL,
    )
    session = _session(runner)
    turn = asyncio.create_task(_run(server, ws, session))
    await _until(lambda: _question_count(ws) >= 1, "a question frame on the socket")
    server._turns.start("c1", session, turn)  # noqa: SLF001

    await server._turns.stop_all("the chat bridge is shutting down")  # noqa: SLF001

    assert turn.done()
    assert runner.cancel_calls >= 1


# --------------------------------------------------------------------------- #
# Orphan tool_result                                                          #
# --------------------------------------------------------------------------- #


_ORPHAN_TOOL_TURN = [
    {"type": "session_started", "session_id": "cs1", "model": "sonnet"},
    {"type": "tool_result", "tool_use_id": "tu_askq", "content": "", "is_error": False},
    {"type": "text_delta", "text": "Hi"},
    {"type": "turn_complete", "session_id": "cs1", "duration_ms": 1, "usage": {"models": [], "reported": False}},
]


@pytest.mark.asyncio
async def test_orphan_tool_result_is_not_persisted() -> None:
    """A tool_result with no recorded tool_start (the control-surface tools'
    leftover) is dropped, so reload doesn't show a phantom '1 tool call'."""
    convos = _FakeConversations()
    await _run(_server(convos), _FakeWs(), _session(_FakeRunner(_ORPHAN_TOOL_TURN)))
    assert "tool_result" not in convos.kinds(), f"orphan persisted: {convos.rows}"
    assert convos.assistant_text() == "Hi"


# --------------------------------------------------------------------------- #
# Input-validation rare states (no turn should start)                         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_empty_message_warns_and_starts_no_turn() -> None:
    convos = _FakeConversations()
    ws = _FakeWs()
    await _server(convos)._handle_user_message(  # noqa: SLF001
        cast("Any", ws), _session(_FakeRunner(_ANSWER_TURN)),
        cast("Any", {"content": "", "conversation_id": "c1", "token": "tok"}),
    )
    assert "empty_message" in ws.codes()
    assert convos.rows == []


@pytest.mark.asyncio
async def test_missing_conversation_id_errors() -> None:
    convos = _FakeConversations()
    ws = _FakeWs()
    await _server(convos)._handle_user_message(  # noqa: SLF001
        cast("Any", ws), _session(_FakeRunner(_ANSWER_TURN)),
        cast("Any", {"content": "hi", "token": "tok"}),
    )
    assert "no_conversation" in ws.codes()


@pytest.mark.asyncio
async def test_geo_restricted_blocks_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """The geo gate denies (external policy): a `geo_restricted` error, no turn."""
    async def _blocked(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(allowed=False, reason="region blocked")
    monkeypatch.setattr("claude_bridge.main.check_region", _blocked)
    convos = _FakeConversations()
    ws = _FakeWs()
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert "geo_restricted" in ws.codes()
    assert convos.rows == []


@pytest.mark.asyncio
async def test_own_llm_gateway_is_not_region_gated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stack pointed at its OWN Anthropic-compatible gateway is not gated.

    The restriction enforces Anthropic's regional terms, and with
    ``ANTHROPIC_BASE_URL`` set no request of ours reaches Anthropic — so the
    gate protects nothing and only blocks a customer who configured the
    product exactly as section 7 of the offline bundle's install guide tells them to.

    The pair with ``test_geo_restricted_blocks_the_turn`` is the point: same
    denying region, opposite outcome, and the ONLY difference is the endpoint.
    Before this fix both said "blocked".
    """
    async def _blocked(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(allowed=False, reason="region blocked")
    monkeypatch.setattr("claude_bridge.main.check_region", _blocked)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://llm.example.test")
    convos = _FakeConversations()
    ws = _FakeWs()
    await _run(_server(convos), ws, _session(_FakeRunner(_ANSWER_TURN)))
    assert "geo_restricted" not in ws.codes()
    assert convos.rows, "the turn must actually run, not merely skip the gate"
