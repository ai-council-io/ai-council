"""Smoke leg 16zm driver: a message sent while an AI Chat turn runs, through the bridge's socket handler.

NOT an entry point. Run by ``scripts/internal/chat-midturn-leg.sh`` with ``uv run python``.

What is real and what is not:

* real — ``BridgeServer.handler`` (sign-in of the socket, the route a message takes, the turn, the
  durable outbox, the persister), the session manager that opens the runner, ``ClaudeCodeRunner`` in
  the AI Chat posture and the ``claude`` binary the settings name;
* stand-ins — the browser socket (feeds two messages, captures frames), the conversation API behind
  the outbox (captures rows), and the outside lookups a socket makes before it may chat: the project
  (a scratch directory), the person's chat permissions, the project's chat settings, friendly
  projects and the region check. None of them is the subject here.

The first message asks for a tool call and a word; the second is sent the moment the first turn's
first tool starts — while the turn runs. Writes one JSON document of evidence — every frame the
socket received, every row history got, how long it took — and judges nothing. The leg judges.

Usage: chat-midturn-driver.py <evidence.json> <budget-seconds>
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from claude_bridge import main as bridge_main
from claude_bridge.chat_policy import ANALYST
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.permissions_client import ChatAccess
from claude_bridge.project_resolver import ResolvedProject

CONVERSATION = "smoke-chat-midturn"
FIRST = "Use the Read tool to read the file notes.txt in the current directory, then reply with the single word ALPHA."
SECOND = "Also reply with the single word BRAVO."
TERMINAL = ("turn_complete", "error")


class _Socket:
    """The browser: one auth frame, then the messages the driver feeds it, then gone."""

    remote_address = ("127.0.0.1", 0)
    request = None

    def __init__(self, token: str) -> None:
        self._auth = json.dumps({"type": "auth", "token": token, "project_id": "smoke"})
        self._inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.frames: list[dict[str, Any]] = []

    async def recv(self) -> str:
        return self._auth

    async def send(self, data: str) -> None:
        try:
            frame = json.loads(data)
        except ValueError:
            frame = {"type": "unparseable", "raw": data[:200]}
        self.frames.append(frame)

    def say(self, content: str) -> None:
        frame = {"type": "user_message", "content": content, "conversation_id": CONVERSATION}
        self._inbox.put_nowait(json.dumps(frame))

    def close(self) -> None:
        self._inbox.put_nowait(None)

    def __aiter__(self) -> _Socket:
        return self

    async def __anext__(self) -> str:
        item = await self._inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def seen(self, *kinds: str) -> bool:
        return any(f.get("type") in kinds for f in self.frames)

    def answered_after_second(self) -> bool:
        """A terminal frame arrived after the second message was acknowledged."""
        acks = [i for i, f in enumerate(self.frames) if f.get("type") == "prompt_request_id"]
        return len(acks) >= 2 and any(f.get("type") in TERMINAL for f in self.frames[acks[1]:])


class _Conversations:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def list_messages(self, _cid: str, _token: str, **_kw: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return []

    async def append_message(self, _cid: str, _token: str, **row: Any) -> None:  # noqa: ANN401
        self.rows.append(row)

    async def aclose(self) -> None:
        return None


class _Project:
    def __init__(self, path: Path) -> None:
        self._path = path

    async def resolve(self, project_id: str, user_token: str = "") -> ResolvedProject:  # noqa: ARG002
        return ResolvedProject(project_id=project_id, project_name="smoke", project_path=str(self._path), owner_id="")


class _MayWrite:
    async def chat_access(self, *_args: Any, **_kwargs: Any) -> ChatAccess:  # noqa: ANN401
        return ChatAccess(view=True, edit=True, profile=ANALYST)

    async def aclose(self) -> None:
        return None


class _NoFriends:
    async def resolve(self, _project_id: str, _token: str) -> tuple[()]:
        return ()


class _NoChoice:
    async def read(self, project_id: str, user_token: str) -> dict[str, object]:
        del project_id, user_token
        return {}


async def _region_allowed(**_kwargs: Any) -> Any:  # noqa: ANN401
    return SimpleNamespace(allowed=True, reason="")


def _server(workdir: Path) -> tuple[BridgeServer, _Conversations]:
    server = BridgeServer(BridgeSettings())
    conversations = _Conversations()
    server._conversations = conversations  # type: ignore[assignment]  # noqa: SLF001
    server._resolver = _Project(workdir)  # type: ignore[assignment]  # noqa: SLF001
    server._permissions = _MayWrite()  # type: ignore[assignment]  # noqa: SLF001
    server._friends = _NoFriends()  # type: ignore[assignment]  # noqa: SLF001
    server._chat_settings = _NoChoice()  # type: ignore[assignment]  # noqa: SLF001
    server._outbox_writer._base_backoff = 0.0  # noqa: SLF001
    server._outbox_writer._max_backoff = 0.0  # noqa: SLF001
    bridge_main.check_region = _region_allowed  # type: ignore[assignment]
    return server, conversations


async def _until(predicate: Any, deadline: float) -> bool:  # noqa: ANN401
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.1)
    return predicate()


async def _drive(server: BridgeServer, socket: _Socket, budget: float) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + budget
    handled = asyncio.create_task(server.handler(socket))  # type: ignore[arg-type]
    socket.say(FIRST)
    await _until(lambda: socket.seen("tool_start", *TERMINAL), deadline)
    # Mid-turn only if a tool started and the turn had not ended: otherwise the model answered
    # without one, and the second message tests the next turn instead — the leg says so.
    second_sent = socket.seen("tool_start") and not socket.seen(*TERMINAL)
    socket.say(SECOND)
    answered = await _until(socket.answered_after_second, deadline)
    socket.close()
    try:
        await asyncio.wait_for(handled, timeout=30)
    except TimeoutError:
        handled.cancel()
    return {"elapsed_s": round(time.monotonic() - started, 2), "timed_out": not answered,
            "second_sent_mid_turn": second_sent, "budget_s": budget}


async def _drain(server: BridgeServer) -> None:
    for _ in range(400):
        if await server._outbox.count() == 0:  # noqa: SLF001
            return
        await server._outbox_writer._drain_once()  # noqa: SLF001


def _frame(f: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "type", "code", "message", "text", "prompt_request_id", "queued", "command_uuid", "state", "conversation_id",
    )
    return {k: f[k] for k in keys if k in f}


async def _run(evidence_path: Path, budget: float) -> None:
    with tempfile.TemporaryDirectory(prefix="smoke-chat-midturn-work-") as work:
        workdir = Path(work)
        (workdir / "notes.txt").write_text("The smoke's chat reads this file.\n", encoding="utf-8")
        server, conversations = _server(workdir)
        token = server._mint_persistence_token("smoke-chat-midturn", company_id="smoke", role="admin")  # noqa: SLF001
        socket = _Socket(token)
        timing = await _drive(server, socket, budget)
        await _drain(server)
    rows = [
        {"kind": r.get("kind"), "prompt_request_id": r.get("prompt_request_id", ""), "content": r.get("content", "")}
        for r in conversations.rows
    ]
    evidence = {**timing, "frames": [_frame(f) for f in socket.frames], "rows": rows}
    evidence_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")


def main() -> None:
    asyncio.run(_run(Path(sys.argv[1]), float(sys.argv[2])))


if __name__ == "__main__":
    main()
