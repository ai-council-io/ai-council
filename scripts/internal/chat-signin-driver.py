"""Smoke leg 16w driver: ONE AI Chat turn through the bridge's own road and a real ``claude``.

NOT an entry point. Run by ``scripts/internal/chat-signin-leg.sh`` with ``uv run python``.

What is real and what is not:

* real — ``BridgeServer._handle_user_message`` (the turn, the error handling, the incremental
  persister, the durable outbox), ``ClaudeCodeRunner`` in the AI Chat posture (one-shot control
  protocol, read-only permission decider) and the ``claude`` binary the settings name;
* stand-ins — the browser socket (captures frames), the conversation API behind the outbox
  (captures rows), and the two outside HTTP lookups a turn makes before it runs — the region
  check and the person's AI Chat permissions (``chat:edit``, ADR-120). Neither is the subject
  here, and without the second every turn is refused as ``permissions_unavailable`` before
  ``claude`` is ever started, which would judge the permission road instead of the sign-in.

Which sign-in ``claude`` sees is decided by the CALLER's environment (``CLAUDE_CONFIG_DIR``,
``AI_COUNCIL_BRIDGE_CLAUDE_CREDENTIALS_PATH``), not here: this file must behave the same for the
dead cell and for the control.

Writes one JSON document of evidence — what the person's socket received, what history holds,
how long the turn took — and judges nothing. The leg judges.

Usage: chat-signin-driver.py <evidence.json> <budget-seconds> <message>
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

from ai_council_shared.auth import AuthInfo
from claude_bridge import main as bridge_main
from claude_bridge.chat_policy import ANALYST
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.permissions_client import ChatAccess
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.question_router import QuestionRouter
from claude_bridge.session_manager import BridgeSession

CONVERSATION = "smoke-chat-signin"


class _Socket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


class _Conversations:
    """The conversation API behind the outbox: every row the turn wrote lands here."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def list_messages(self, _cid: str, _token: str) -> list[dict[str, Any]]:
        return []

    async def append_message(self, _cid: str, _token: str, **row: Any) -> None:  # noqa: ANN401
        self.rows.append(row)

    async def append_messages_batch(
        self, _cid: str, _token: str, rows: list[dict[str, Any]],
    ) -> None:
        self.rows.extend(rows)

    async def aclose(self) -> None:
        return None


async def _no_tools(_tool: str, _input: dict[str, Any]) -> tuple[bool, str]:
    return False, "the smoke's chat turn runs no tools"


async def _region_allowed(**_kwargs: Any) -> Any:  # noqa: ANN401
    return SimpleNamespace(allowed=True, reason="")


class _MayWrite:
    """The person may read and write this chat, in the read-only analyst posture."""

    async def chat_access(
        self, _token: str, _user_id: str, _project_id: str, *, is_owner: bool,  # noqa: ARG002
    ) -> ChatAccess:
        return ChatAccess(view=True, edit=True, profile=ANALYST)


class _NoChoice:
    """The project's settings read — the one hop that would need the gateway.

    This leg is about a DEAD SIGN-IN, not about which model the chat runs: the throwaway
    token it uses is not one api-gateway knows, so the real read answers 401 and the turn
    would refuse before the CLI ever starts. An empty blob means the project chose
    nothing; the offer's default is the model, which is the same road an unconfigured
    project takes.
    """

    async def read(self, project_id: str, user_token: str) -> dict[str, object]:
        del project_id, user_token
        return {}


async def _run(evidence_path: Path, budget: float, message: str) -> None:
    settings = BridgeSettings()
    server = BridgeServer(settings)
    conversations = _Conversations()
    server._conversations = conversations  # type: ignore[assignment]  # noqa: SLF001
    server._outbox_writer._base_backoff = 0.0  # noqa: SLF001
    server._outbox_writer._max_backoff = 0.0  # noqa: SLF001
    bridge_main.check_region = _region_allowed  # type: ignore[assignment]
    server._permissions = _MayWrite()  # type: ignore[assignment]  # noqa: SLF001
    server._chat_settings = _NoChoice()  # type: ignore[assignment]  # noqa: SLF001

    with tempfile.TemporaryDirectory(prefix="smoke-chat-signin-work-") as workdir:
        await _one_turn(server, settings, conversations, Path(workdir), evidence_path, budget, message)


async def _one_turn(  # noqa: PLR0913 — one turn needs every stand-in the leg built
    server: BridgeServer,
    settings: BridgeSettings,
    conversations: _Conversations,
    workdir: Path,
    evidence_path: Path,
    budget: float,
    message: str,
) -> None:
    runner = ClaudeCodeRunner(
        settings,
        council_ambient=False,
        strict_mcp_config=True,
        question_router=QuestionRouter(),
        permission_decider=_no_tools,
    )
    session = BridgeSession(
        session_id=CONVERSATION,
        auth=AuthInfo(user_id="smoke-chat-signin", email="smoke@example.invalid"),
        project=ResolvedProject(
            project_id="smoke", project_name="smoke", project_path=str(workdir),
        ),
        runner=runner,
    )
    socket = _Socket()

    started = time.monotonic()
    timed_out = False
    try:
        await asyncio.wait_for(
            server._handle_user_message(  # noqa: SLF001
                socket,  # type: ignore[arg-type]
                session,
                {"type": "user_message", "content": message,  # type: ignore[typeddict-item]
                 "conversation_id": CONVERSATION, "token": ""},
            ),
            timeout=budget,
        )
    except TimeoutError:
        timed_out = True
    elapsed = time.monotonic() - started
    await runner.close()

    for _ in range(200):
        if await server._outbox.count() == 0:  # noqa: SLF001
            break
        await server._outbox_writer._drain_once()  # noqa: SLF001

    frames = []
    for raw in socket.sent:
        try:
            frames.append(json.loads(raw))
        except ValueError:
            frames.append({"type": "unparseable", "raw": raw[:200]})
    evidence = {
        "elapsed_s": round(elapsed, 2),
        "timed_out": timed_out,
        "budget_s": budget,
        "frames": [
            {k: f.get(k) for k in ("type", "code", "message", "text") if k in f}
            for f in frames
        ],
        "rows": [
            {"kind": r.get("kind"), "content": r.get("content", "")}
            for r in conversations.rows
        ],
    }
    evidence_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")


def main() -> None:
    evidence_path, budget, message = Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
    asyncio.run(_run(evidence_path, budget, message))


if __name__ == "__main__":
    main()
