"""Phase 0 — incremental chat persistence + guaranteed terminal row.

Unit tests for ``_IncrementalTurnPersister`` (text buffering + flush-on-boundary,
tool ordering, orphan tool_result drop, GUARANTEED terminal row on every
``finalize_*`` path) — now writing to the DURABLE OUTBOX rather than the network.
Plus server-level coverage of the outbox-backed persistence path: the bridge
mints its own token per delivery, enqueues durably, and a cancelled turn still
terminalises (the Share-409 fix) once the outbox is drained.
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from ai_council_shared.auth import AuthInfo, validate_jwt
from claude_bridge.chat_inbox import Row, enqueue_row
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer, _IncrementalTurnPersister
from claude_bridge.outbox import OutboxRecord, TerminalPersistError, TransientPersistError
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.protocol import TokenUsage
from claude_bridge.question_router import QuestionRouter
from claude_bridge.session_manager import BridgeSession

from tests.unit.test_claude_bridge.test_chat_turn_e2e import _MayChat

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"

#: A turn whose spend nobody measured — the shape the bridge's extractors report it in.
_UNKNOWN: TokenUsage = {"models": [], "reported": False}


# --------------------------------------------------------------------------- #
# Fakes                                                                        #
# --------------------------------------------------------------------------- #


class _FakeOutbox:
    """Records enqueued rows; can fail an enqueue (permanently or once).

    Stands in for :class:`PersistenceOutbox` in persister unit tests — the
    persister only calls ``enqueue``.
    """

    def __init__(self, *, fail_kinds: set[str] | None = None) -> None:
        self.rows: list[dict[str, Any]] = []
        self._fail_kinds = fail_kinds or set()
        self._fail_once: set[str] = set()

    def fail_once(self, kind: str) -> None:
        self._fail_once.add(kind)

    async def enqueue(self, **row: Any) -> None:  # noqa: ANN401
        kind = row.get("kind", "")
        if kind in self._fail_once:
            self._fail_once.discard(kind)
            msg = f"transient enqueue failure ({kind})"
            raise RuntimeError(msg)
        if kind in self._fail_kinds:
            msg = f"enqueue failure ({kind})"
            raise RuntimeError(msg)
        self.rows.append(row)

    def kinds(self) -> list[str]:
        return [str(r.get("kind", "")) for r in self.rows]

    def text(self) -> str:
        return "".join(
            r.get("content", "") for r in self.rows if r.get("kind") == "assistant_text"
        )


class _DeliverySink:
    """Fake ConversationClient (delivery target) — records rows + the token used."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.tokens: list[str] = []

    async def list_messages(self, _cid: str, tok: str) -> list[dict[str, Any]]:
        self.tokens.append(tok)
        return []

    async def append_message(self, _cid: str, tok: str, **row: Any) -> None:  # noqa: ANN401
        self.tokens.append(tok)
        self.rows.append(row)

    async def aclose(self) -> None:
        return None

    def kinds(self) -> list[str]:
        return [str(r.get("kind", "")) for r in self.rows]

    def text(self) -> str:
        return "".join(
            r.get("content", "") for r in self.rows if r.get("kind") == "assistant_text"
        )


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


class _HangingRunner:
    """Streams a couple of events, then hangs until the task is cancelled."""

    def __init__(self) -> None:
        self.interactive = True
        self.is_running = False
        self.last_stderr = ""
        self.question_router = QuestionRouter()
        self._started = asyncio.Event()

    async def run_turn(self, **_kwargs: Any) -> Any:  # noqa: ANN401
        yield {"type": "session_started", "session_id": "cs1", "model": "sonnet"}
        yield {"type": "text_delta", "text": "par"}
        self._started.set()
        await asyncio.Event().wait()  # hang until cancelled
        yield {"type": "turn_complete", "session_id": "cs1", "duration_ms": 0, "usage": _UNKNOWN}

    async def interject(self, content: str) -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None:
        return None

    def resolve_pending_questions(self, _answer: str = "") -> int:
        return 0

    def detach_questions(self) -> int:
        return 0

    async def wait_started(self) -> None:
        await self._started.wait()


def _persister(outbox: _FakeOutbox) -> _IncrementalTurnPersister:
    return _IncrementalTurnPersister(
        cast("Any", outbox), "c1", AuthInfo(user_id="u1", email="u@e.test", company_id="co-1"),
        "prid-1", logging.getLogger("test"),
    )


def _server() -> BridgeServer:
    # ``:memory:`` outbox keeps the test isolated and off-disk.
    server = BridgeServer(BridgeSettings(jwt_secret=_SECRET, wal_path=":memory:"))
    # A permitted writer: the turns here are about persistence, not access (ADR-120).
    server._permissions = cast("Any", _MayChat())  # noqa: SLF001

    # The per-turn model read asks the gateway and this host's CLI config (ADR-207).
    async def _model(project_id: str, user_token: str) -> str:
        del project_id, user_token
        return "claude-sonnet-5"

    server._resolve_chat_model = _model  # type: ignore[method-assign]  # noqa: SLF001
    return server


async def _drain(server: BridgeServer) -> None:
    """Run the writer until the outbox is empty (delivers to _conversations)."""
    while await server._outbox.count() > 0:  # noqa: SLF001
        await server._outbox_writer._drain_once()  # noqa: SLF001


# --------------------------------------------------------------------------- #
# Persister unit tests — now write to the outbox                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_text_buffered_and_flushed_on_terminal() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "session_started", "session_id": "s", "model": "sonnet"})
    await p.on_event({"type": "text_delta", "text": "Hel"})
    await p.on_event({"type": "text_delta", "text": "lo"})
    assert ob.text() == ""  # buffered, not yet flushed
    spent: TokenUsage = {"reported": True, "models": [{
        "model": "claude-sonnet-5-5", "input_tokens": 4, "output_tokens": 9, "cache_read_tokens": 100,
        "cache_creation_tokens": 20, "cache_creation_five_minute_tokens": 0, "cache_creation_one_hour_tokens": 20,
        "thinking_tokens": 0}]}
    await p.on_event({"type": "turn_complete", "session_id": "s", "duration_ms": 5, "usage": spent})
    assert ob.text() == "Hello"
    assert ob.kinds() == ["assistant_text", "turn_complete"]
    # The final text is the ANSWER — it carries no interim mark.
    text = next(r for r in ob.rows if r["kind"] == "assistant_text")
    assert text["payload"] is None
    tc = next(r for r in ob.rows if r["kind"] == "turn_complete")
    assert tc["payload"]["model"] == "sonnet"  # captured from session_started
    # The turn's tokens, as the runner reported them; no price (owner decision 2026-10-28).
    assert tc["payload"]["tokens"] == spent and "cost_usd" not in tc["payload"]
    assert p.terminal_written is True


@pytest.mark.asyncio
async def test_text_flushed_before_tool_preserves_order() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "text_delta", "text": "before"})
    await p.on_event(
        {"type": "tool_start", "tool_use_id": "t1", "tool": "Read", "input": {}},
    )
    await p.on_event(
        {"type": "tool_result", "tool_use_id": "t1", "content": "ok", "is_error": False},
    )
    await p.on_event({"type": "text_delta", "text": "after"})
    await p.finalize_success()
    assert ob.kinds() == [
        "assistant_text", "tool_start", "tool_result", "assistant_text", "turn_complete",
    ]
    texts = [r for r in ob.rows if r["kind"] == "assistant_text"]
    assert [r.get("content") for r in texts] == ["before", "after"]
    # The text said before a tool call is ACTIVITY, not the answer: marked so
    # the UI can keep it beside the tools instead of starting the reply with it.
    assert texts[0]["payload"] == {"interim": True}
    assert texts[1]["payload"] is None


@pytest.mark.asyncio
async def test_turn_seq_is_stable_and_increments_per_row() -> None:
    # A stable, gap-free turn_seq per row is what makes a re-send idempotent at
    # the DB (conversation_id, prompt_request_id, kind, turn_seq).
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "text_delta", "text": "hi"})
    await p.on_event(
        {"type": "tool_start", "tool_use_id": "t1", "tool": "Read", "input": {}},
    )
    await p.on_event(
        {"type": "turn_complete", "session_id": "s", "duration_ms": 0, "usage": _UNKNOWN},
    )
    assert [(r["kind"], r["turn_seq"]) for r in ob.rows] == [
        ("assistant_text", 1), ("tool_start", 2), ("turn_complete", 3),
    ]


@pytest.mark.asyncio
async def test_orphan_tool_result_dropped() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event(
        {"type": "tool_result", "tool_use_id": "ghost", "content": "x", "is_error": False},
    )
    await p.finalize_success()
    assert "tool_result" not in ob.kinds()


@pytest.mark.asyncio
async def test_question_raised_persisted_as_question_row() -> None:
    # A parked AskUserQuestion is persisted as a ``question`` row so a reloaded
    # tab recovers it from history (single source of truth) — not just from the
    # ephemeral live frame.
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "text_delta", "text": "let me ask: "})
    spec = '{"kind":"question","questions":[{"question":"Which?","options":[]}]}'
    await p.on_event({"type": "question_raised", "question_id": "q1", "question": spec})
    # text flushed before the question row, then the question row itself
    assert ob.kinds() == ["assistant_text", "question"]
    text = next(r for r in ob.rows if r["kind"] == "assistant_text")
    assert text["payload"] == {"interim": True}
    qrow = ob.rows[-1]
    assert qrow["payload"] == {"question_id": "q1", "question": spec}
    assert qrow["role"] == "assistant"


@pytest.mark.asyncio
async def test_persist_answer_writes_question_answered_row() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.persist_answer("q1", '{"answers":{"Which?":"gateway"}}')
    (row,) = ob.rows
    assert row["kind"] == "question_answered"
    assert row["role"] == "user"
    assert row["content"] == '{"answers":{"Which?":"gateway"}}'
    assert row["payload"] == {"question_id": "q1"}


@pytest.mark.asyncio
async def test_finalize_success_writes_terminal_when_no_turn_complete_event() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "text_delta", "text": "hi"})
    await p.finalize_success()  # runner never emitted turn_complete
    assert ob.kinds() == ["assistant_text", "turn_complete"]
    assert p.terminal_written is True


@pytest.mark.asyncio
async def test_finalize_error_flushes_partial_and_writes_error() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "text_delta", "text": "partial"})
    await p.finalize_error("boom")
    assert ob.kinds() == ["assistant_text", "error"]
    assert ob.text() == "partial"  # partial answer is durable (I1)


@pytest.mark.asyncio
async def test_double_finalize_does_not_duplicate_terminal() -> None:
    ob = _FakeOutbox()
    p = _persister(ob)
    await p.on_event({"type": "turn_complete", "session_id": "s", "duration_ms": 0, "usage": _UNKNOWN})
    await p.finalize_success()  # a second terminal attempt
    assert ob.kinds().count("turn_complete") == 1


@pytest.mark.asyncio
async def test_failed_enqueue_terminal_is_retried_by_later_finalize() -> None:
    # If the LOCAL durable write of the terminal fails (e.g. disk), a later
    # finalize must re-enqueue it — the conversation never stays non-terminal.
    ob = _FakeOutbox()
    p = _persister(ob)
    ob.fail_once("turn_complete")
    await p.on_event({"type": "turn_complete", "session_id": "s", "duration_ms": 0, "usage": _UNKNOWN})
    assert p.terminal_written is False
    assert "turn_complete" not in ob.kinds()
    await p.finalize_success()  # retries — terminal must still land
    assert "turn_complete" in ob.kinds()
    assert p.terminal_written is True


# --------------------------------------------------------------------------- #
# Server-level: outbox-backed persistence + bridge-minted tokens              #
# --------------------------------------------------------------------------- #


def test_mint_persistence_token_is_a_valid_session_token() -> None:
    token = _server()._mint_persistence_token("u-42", company_id="co-42", role="admin")  # noqa: SLF001
    info = validate_jwt(token, _SECRET)
    assert info.user_id == "u-42"
    assert info.jwt_type == "session"
    # The tenant and the role are read off the token by every gate the chat answers to.
    assert (info.company_id, info.role) == ("co-42", "admin")


@pytest.mark.asyncio
async def test_persist_user_message_enqueues_durably() -> None:
    server = _server()
    session = BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="owner-1", email="o@x.test"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
    )
    ok = await enqueue_row(server._outbox, session.auth, Row("c1", "prid", "user", "user_message", "hi"))  # noqa: SLF001
    assert ok is True
    (row,) = await server._outbox.peek()  # noqa: SLF001
    assert row.kind == "user_message"
    assert row.turn_seq == 0
    assert row.user_id == "owner-1"


@pytest.mark.asyncio
async def test_deliver_mints_a_valid_token_and_sends() -> None:
    # The writer's delivery path mints a fresh token per attempt (never a stored
    # one) and forwards the row to the conversation client.
    server = _server()
    sink = _DeliverySink()
    server._conversations = cast("Any", sink)  # noqa: SLF001
    rec = OutboxRecord(
        id=1, conversation_id="c1", user_id="owner-2", company_id="co-2", writer_role="admin",
        role="assistant", kind="assistant_text", content="hi", payload=None, attachments=None,
        prompt_request_id="prid", turn_seq=1, attempts=0,
    )
    await server._deliver_outbox_record(rec)  # noqa: SLF001
    assert sink.kinds() == ["assistant_text"]
    info = validate_jwt(sink.tokens[0], _SECRET)  # fresh, valid, right identity
    assert (info.user_id, info.company_id, info.role) == ("owner-2", "co-2", "admin")


def _http_error(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://gw/x")
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(status, request=req))


@pytest.mark.asyncio
# 403 is here since the gateway gates a turn's opening row on `chat:edit` (ADR-120): a writer
# who lost the grant does not get it back by waiting, and the outbox drains in strict FIFO order,
# so a row retried forever would wedge every conversation queued behind it.
@pytest.mark.parametrize("status", [400, 403, 404, 422])
async def test_deliver_maps_4xx_to_terminal(status: int) -> None:
    server = _server()

    async def _raise(*_a: Any, **_k: Any) -> None:  # noqa: ANN401
        raise _http_error(status)

    server._conversations = cast("Any", SimpleNamespace(append_message=_raise))  # noqa: SLF001
    rec = OutboxRecord(
        id=1, conversation_id="c1", user_id="u", company_id="co-1", writer_role="user",
        role="user", kind="user_message", content="x", payload=None, attachments=None,
        prompt_request_id="p", turn_seq=0, attempts=0,
    )
    with pytest.raises(TerminalPersistError):
        await server._deliver_outbox_record(rec)  # noqa: SLF001


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 429, 500, 503])
async def test_deliver_maps_other_status_to_transient(status: int) -> None:
    server = _server()

    async def _raise(*_a: Any, **_k: Any) -> None:  # noqa: ANN401
        raise _http_error(status)

    server._conversations = cast("Any", SimpleNamespace(append_message=_raise))  # noqa: SLF001
    rec = OutboxRecord(
        id=1, conversation_id="c1", user_id="u", company_id="co-1", writer_role="user",
        role="user", kind="user_message", content="x", payload=None, attachments=None,
        prompt_request_id="p", turn_seq=0, attempts=0,
    )
    with pytest.raises(TransientPersistError):
        await server._deliver_outbox_record(rec)  # noqa: SLF001


@pytest.mark.asyncio
async def test_load_transcript_uses_minted_token() -> None:
    server = _server()
    sink = _DeliverySink()
    server._conversations = cast("Any", sink)  # noqa: SLF001
    session = BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="owner-3", email="o@x.test"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
    )
    _msgs, ok = await server._load_transcript(session, "c1")  # noqa: SLF001
    assert ok is True
    info = validate_jwt(sink.tokens[0], _SECRET)
    assert info.user_id == "owner-3"


# --------------------------------------------------------------------------- #
# Integration: a cancelled turn still terminalises once the outbox drains     #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_cancelled_turn_persists_terminal_and_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _ok(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(allowed=True, reason="")
    monkeypatch.setattr("claude_bridge.main.check_region", _ok)

    server = _server()
    sink = _DeliverySink()
    server._conversations = cast("Any", sink)  # noqa: SLF001
    runner = _HangingRunner()
    session = BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
        runner=cast("Any", runner),
    )
    ws = _FakeWs()
    turn = asyncio.create_task(
        server._handle_user_message(  # noqa: SLF001
            cast("Any", ws), session,
            cast("Any", {"content": "hi", "conversation_id": "c1", "token": "tok"}),
        ),
    )
    await asyncio.wait_for(runner.wait_started(), timeout=1.0)

    # Whoever stops the turn records WHY on the session; the terminal row a
    # person reads must name that cause (defect 2026-11-09: the row said only
    # "Response interrupted before completion", which names nothing).
    session.turn_stop_reason = "a newer message replaced this turn"
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    # The shielded finalize runs detached and ENQUEUES the terminal; wait for it
    # to land in the durable outbox, then drain to the delivery sink.
    async def _outbox_has_error() -> bool:
        return any(r.kind == "error" for r in await server._outbox.peek(100))  # noqa: SLF001

    deadline = asyncio.get_running_loop().time() + 1.0
    while not await _outbox_has_error():
        if asyncio.get_running_loop().time() > deadline:
            msg = "error row not enqueued in time"
            raise AssertionError(msg)
        await asyncio.sleep(0.005)
    await _drain(server)

    assert "error" in sink.kinds()  # terminal row delivered despite cancellation
    assert sink.text() == "par"      # the partial answer is durable too
    assert any(
        "a newer message replaced this turn" in str(r.get("content", ""))
        for r in sink.rows if r.get("kind") == "error"
    ), f"the terminal row does not name what stopped the turn: {sink.rows}"
