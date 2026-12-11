"""Phase 3 — chat live-resume via the per-conversation replay hub.

A socket that (re)connects mid-turn sends ``resume_stream`` and must receive the
turn's BUFFERED events (replay of what it missed) followed by the LIVE
continuation, ending on the turn's terminal — so a navigated-away / reloaded
chat resumes token-by-token instead of only reappearing on a manual reload.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.protocol import TokenUsage
from claude_bridge.question_router import QuestionRouter
from claude_bridge.session_manager import BridgeSession

from tests.unit.test_claude_bridge.test_chat_turn_e2e import HANG_GUARD_S, _MayChat

#: A turn whose spend nobody measured — the shape the bridge's extractors report it in.
_UNKNOWN: TokenUsage = {"models": [], "reported": False}


@pytest.fixture(autouse=True)
def _allow_region(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(allowed=True, reason="")
    monkeypatch.setattr("claude_bridge.main.check_region", _ok)


class _FakeConvos:
    async def list_messages(self, _cid: str, _tok: str) -> list[dict[str, Any]]:
        return []

    async def append_message(self, _cid: str, _tok: str, **_row: Any) -> None:  # noqa: ANN401
        return None

    async def aclose(self) -> None:
        return None


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)

    def frames(self) -> list[dict[str, Any]]:
        return [json.loads(s) for s in self.sent]


class _GatedRunner:
    """Streams session_started + 'AAA', signals, waits for a gate, then streams
    'BBB' + turn_complete — so a test can attach a resume mid-turn."""

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate
        self.interactive = True
        self.is_running = False
        self.last_stderr = ""
        self.question_router = QuestionRouter()
        self.first_done = asyncio.Event()

    async def run_turn(self, **_kwargs: Any) -> Any:  # noqa: ANN401
        yield {"type": "session_started", "session_id": "cs1", "model": "sonnet"}
        yield {"type": "text_delta", "text": "AAA"}
        self.first_done.set()
        await self._gate.wait()
        yield {"type": "text_delta", "text": "BBB"}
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


def _session(runner: _GatedRunner) -> BridgeSession:
    return BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
        runner=cast("Any", runner),
    )


@pytest.mark.asyncio
async def test_resume_replays_buffer_then_streams_continuation() -> None:
    server = BridgeServer(BridgeSettings(
        claude_token_autorefresh_enabled=False, wal_path=":memory:",
        # The turn mints a per-session MCP token, and shared.auth refuses to
        # sign with an empty secret. Without this the run fails before it ever
        # buffers a chunk, and the test times out waiting for one.
        jwt_secret="a-test-secret-that-is-at-least-32-bytes",
    ))
    server._conversations = cast("Any", _FakeConvos())  # noqa: SLF001
    server._permissions = cast("Any", _MayChat())  # noqa: SLF001

    # The model read asks the gateway and this host's CLI config (ADR-207) — both
    # external to this test, which is about resume buffering.
    async def _model(project_id: str, user_token: str) -> str:
        del project_id, user_token
        return "claude-sonnet-5"

    server._resolve_chat_model = _model  # type: ignore[method-assign]  # noqa: SLF001
    gate = asyncio.Event()
    runner = _GatedRunner(gate)
    ws1 = _FakeWs()

    turn = asyncio.create_task(
        server._handle_user_message(  # noqa: SLF001
            cast("Any", ws1), _session(runner),
            cast("Any", {"content": "hi", "conversation_id": "c1", "token": "tok"}),
        ),
    )
    # Wait until 'AAA' has been buffered (turn is mid-stream).
    await asyncio.wait_for(runner.first_done.wait(), timeout=HANG_GUARD_S)

    # A second socket reconnects mid-turn and resumes.
    ws2 = _FakeWs()
    resume = asyncio.create_task(server._drain_resume_to_ws(cast("Any", ws2), "c1"))  # noqa: SLF001
    await asyncio.sleep(0.02)  # let it drain the replay buffer (session_started, AAA)

    gate.set()  # let the turn finish (BBB + turn_complete)
    await asyncio.wait_for(turn, timeout=HANG_GUARD_S)
    await asyncio.wait_for(resume, timeout=HANG_GUARD_S)

    texts = "".join(
        f["text"] for f in ws2.frames() if f.get("type") == "text_delta"
    )
    assert texts == "AAABBB", f"resume missed part of the turn: {ws2.frames()}"
    assert any(f.get("type") == "turn_complete" for f in ws2.frames())


@pytest.mark.asyncio
async def test_resume_for_no_inflight_turn_is_clean_noop() -> None:
    """Resuming a conversation with no in-flight turn returns immediately
    (one-shot EOF) and sends nothing — never blocks."""
    server = BridgeServer(BridgeSettings(
        claude_token_autorefresh_enabled=False, wal_path=":memory:",
    ))
    ws = _FakeWs()
    await asyncio.wait_for(
        server._drain_resume_to_ws(cast("Any", ws), "unknown-conv"),  # noqa: SLF001
        timeout=HANG_GUARD_S,
    )
    assert ws.sent == []
