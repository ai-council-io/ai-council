"""Smoke leg driver: ONE AI Chat turn — the model the PROJECT chose, or the refusal.

NOT an entry point. Run by ``scripts/internal/chat-model-leg.sh`` with ``uv run python``.

What is real and what is not:

* real — ``BridgeServer._handle_user_message`` (the turn), the per-turn model read it
  performs through ``_resolve_chat_model``, the offer built from THIS host's ``claude``
  configuration (``read_host_claude_settings``), ``ClaudeCodeRunner`` in the AI Chat
  posture, and the ``claude`` binary the settings name;
* stand-ins — the browser socket (captures frames), the conversation API behind the
  outbox, the two outside HTTP lookups a turn makes (region check and ``chat:edit``),
  and the project's settings READ, which is the one hop that would need the gateway.

The evidence says what the person's socket received; this file judges nothing.

Usage: chat-model-driver.py <evidence.json> <budget-seconds> <message> <mode>
       mode = auto    — pick an offered model that is NOT the first (so a default cannot
                        pass for a choice), and record which one
              stale   — store a model this installation does not offer; the turn must be
                        refused before ``claude`` runs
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
from ai_council_shared.host_claude import read_host_claude_settings
from claude_bridge import main as bridge_main
from claude_bridge.chat_models import ChatModelOffer
from claude_bridge.chat_policy import ANALYST
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.permissions_client import ChatAccess
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.question_router import QuestionRouter
from claude_bridge.session_manager import BridgeSession

CONVERSATION = "smoke-chat-model"
STALE_MODEL = "not-offered-by-this-installation"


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


class _Choice:
    """The project's settings read (the gateway hop), fixed for this run."""

    def __init__(self, model: str) -> None:
        self.model = model

    async def read(self, project_id: str, user_token: str) -> dict[str, object]:
        del project_id, user_token
        return {"chat": {"model": self.model}}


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


def _chosen_model(mode: str) -> tuple[str, str]:
    """(model to store, a note naming the offer) — or raise LookupError with the reason."""
    if mode == "stale":
        return STALE_MODEL, "a value no offer can contain"
    settings = read_host_claude_settings()
    offer = ChatModelOffer.from_host(settings)
    if not settings.models:
        msg = (
            f"{settings.path} names no model "
            f"(problem={settings.problem!r}); the built-in list may not be served here"
        )
        raise LookupError(msg)
    # NOT the default: a turn that ignored the project's choice would run the first
    # model, and picking the second makes that mistake visible.
    ids = [model.id for model in offer.models]
    chosen = ids[1] if len(ids) > 1 else ids[0]
    return chosen, f"{offer.source}: {', '.join(offer.ids)}"


async def _run(evidence_path: Path, budget: float, message: str, mode: str) -> None:
    try:
        chosen, offer_note = _chosen_model(mode)
    except LookupError as exc:
        evidence_path.write_text(
            json.dumps({"skip": str(exc)}, indent=2), encoding="utf-8",
        )
        return
    except Exception as exc:  # noqa: BLE001 — an unreadable list is a declared skip
        evidence_path.write_text(
            json.dumps({"skip": f"the host model list cannot be built: {exc}"}, indent=2),
            encoding="utf-8",
        )
        return

    bridge_main.check_region = _region_allowed  # type: ignore[assignment]
    settings = BridgeSettings()
    server = BridgeServer(settings)
    conversations = _Conversations()
    server._conversations = conversations  # type: ignore[assignment]  # noqa: SLF001
    server._outbox_writer._base_backoff = 0.0  # noqa: SLF001
    server._outbox_writer._max_backoff = 0.0  # noqa: SLF001
    server._permissions = _MayWrite()  # type: ignore[assignment]  # noqa: SLF001
    server._chat_settings = _Choice(chosen)  # type: ignore[assignment]  # noqa: SLF001

    with tempfile.TemporaryDirectory(prefix="smoke-chat-model-work-") as workdir:
        await _one_turn(
            server, settings, conversations, Path(workdir), evidence_path,
            budget, message, chosen, offer_note, mode,
        )


async def _one_turn(  # noqa: PLR0913 — one turn needs every stand-in the leg built
    server: BridgeServer,
    settings: BridgeSettings,
    conversations: _Conversations,
    workdir: Path,
    evidence_path: Path,
    budget: float,
    message: str,
    chosen: str,
    offer_note: str,
    mode: str,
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
        auth=AuthInfo(user_id="smoke-chat-model", email="smoke@example.invalid"),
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
        "mode": mode,
        "chosen": chosen,
        "offer": offer_note,
        "elapsed_s": round(elapsed, 2),
        "timed_out": timed_out,
        "budget_s": budget,
        "frames": [
            {k: f.get(k) for k in ("type", "code", "message", "text", "model") if k in f}
            for f in frames
        ],
        "rows": [
            {"kind": r.get("kind"), "content": r.get("content", "")}
            for r in conversations.rows
        ],
    }
    evidence_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")


def main() -> None:
    evidence_path, budget, message, mode = (
        Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3], sys.argv[4],
    )
    asyncio.run(_run(evidence_path, budget, message, mode))


if __name__ == "__main__":
    main()
