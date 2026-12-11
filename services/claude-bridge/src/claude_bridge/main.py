"""WebSocket server entry point for the Claude Code bridge."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import getpass
import json
import logging
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx
import structlog
import websockets
from ai_council_shared.claude_cli_calls import ClaudeCallMeter
from ai_council_shared.host_claude import read_host_claude_settings
from resumable_turn_stream import EOF, ReplayHub
from websockets.asyncio.server import ServerConnection

from claude_bridge.attachments import attachment_descriptors, save_attachments
from claude_bridge.auth import AuthInfo, mint_session_token, validate_jwt
from claude_bridge.chat_inbox import ChatInbox, Row, enqueue_row
from claude_bridge.chat_models import (
    ChatModelOffer,
    ChatModelsSettingError,
    UnusableChatModelError,
    read_chat_settings,
)
from claude_bridge.chat_settings_client import ChatSettingsClient, ChatSettingsUnreadableError
from claude_bridge.chat_settings_http import ChatSettingsHttp, server_logger
from claude_bridge.claude_code_runner import build_replay_prompt
from claude_bridge.client_ip import extract_client_ip, parse_trusted_networks
from claude_bridge.config import BridgeSettings
from claude_bridge.conversation_client import ConversationClient
from claude_bridge.friendly_projects import FriendlyProjectsClient
from claude_bridge.geo_check import check_region, region_check_applies
from claude_bridge.oauth_health import auth_failure_is_terminal, signin_failure_message
from claude_bridge.outbox import (
    OutboxRecord,
    OutboxWriter,
    PersistenceOutbox,
    ProcessingPersistError,
    TerminalPersistError,
    TransientPersistError,
)
from claude_bridge.permissions_client import PermissionsClient
from claude_bridge.project_resolver import (
    ProjectNotAnalyzedError,
    ProjectResolver,
    ResolvedProject,
)
from claude_bridge.protocol import (
    AnswerQuestionMessage,
    CancelMessage,
    PromptRequestIdResponse,
    ServerMessage,
    SessionInitResponse,
    UserMessageMessage,
    parse_client_message,
    serialize_server_message,
)
from claude_bridge.runner_protocol import CancelOutcome
from claude_bridge.session_manager import BridgeSession, SessionManager
from claude_bridge.socket_sessions import SocketSessions
from claude_bridge.stop_signal import run_until_sigterm
from claude_bridge.turn_lifecycle import (
    BRIDGE_SHUTTING_DOWN,
    QueuedMessage,
    TurnRegistry,
    interrupted_message,
)
from claude_bridge.user_mcp_config import write_user_mcp_config
from claude_bridge.ws_send import (
    send_cancel_ack,
    send_error,
    send_frame,
    send_warning,
    stream_frame,
    turn_frame,
)

logger = structlog.get_logger(__name__)

# What a person is told when the chat refuses them (ADR-120). Each names the grant to ask an
# administrator for; the unreadable case says it is a hiccup, not a missing grant.
_NO_VIEW = (
    "Your role does not include this project's AI Chat. "
    "Ask an administrator for the AI Chat · View permission."
)
_NO_EDIT = (
    "You can read this project's AI Chat but not write in it. "
    "Ask an administrator for the AI Chat · Edit permission."
)
_ACCESS_UNREADABLE = (
    "Could not check your AI Chat permissions on this project — try again in a moment."
)
_NOT_KEPT = "The chat server could not keep your message. Send it again."
_NOT_YOURS = "This conversation belongs to someone else: you cannot write in it."
_TOO_MANY_TURNS = (
    "Too many of your chats are answering at once. Wait for one of them to finish, "
    "or stop one, then send this again."
)


def _owns(project: ResolvedProject, user_id: str) -> bool:
    """The owner bypass. A legacy project with no owner has none — the server's safe default."""
    return bool(project.owner_id) and project.owner_id == user_id


# Application-level heartbeat interval.  10 s is tighter than every NAT
# mapping timeout we've seen in the wild (≥30 s) and matches the
# workspace task_ws heartbeat — see config rationale in
# `services/api-gateway/src/api_gateway/routes/task_ws.py::_app_heartbeat`.
_HEARTBEAT_INTERVAL_SECONDS: float = 10.0


async def _app_heartbeat(ws: ServerConnection) -> None:
    """Periodic ``{"type": "ping"}`` keep-alive on an idle connection.

    Background task lifecycle is owned by :meth:`BridgeServer.handler`,
    which cancels the task in its ``finally`` block.  Each individual
    send is wrapped in ``suppress`` so a momentarily-closed socket
    doesn't kill the task before the outer cancellation lands.
    """
    try:
        while True:
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
            try:
                await ws.send(json.dumps({"type": "ping"}))
            except websockets.exceptions.ConnectionClosed:
                # Socket is gone — the message loop's `async for` will
                # exit on the same condition and the outer `finally`
                # will cancel us; nothing more to do here.
                return
            except Exception:
                # Defensive: don't let a transient send error abort the
                # heartbeat.  If something is structurally broken,
                # the outer cancel will catch us.
                logger.debug("Heartbeat send raised", exc_info=True)
    except asyncio.CancelledError:
        return


@dataclass
class _ParkedQuestion:
    """A turn blocked server-side on a human answer (AskUserQuestion / plan).

    ``session`` owns the parked runner (the claude subprocess waiting on the
    tool result); ``persister`` is the turn's incremental persister, used to
    write the ``question_answered`` row through the same monotonic ``turn_seq``
    sequence. Routing ``answer_question`` here (by question_id) lets a tab that
    reconnected after a reload answer a turn parked on the PRE-reload session.
    """

    session: BridgeSession
    conversation_id: str
    persister: _IncrementalTurnPersister


@dataclass
class _TurnRecord:
    """Accumulates a turn's assistant output for post-stream persistence.

    The bridge streams events to the WS live and, in parallel, records the
    pieces it needs to persist once the turn completes: the aggregated
    assistant text, the model, per-turn cost/duration, and the ordered tool
    rows (kept as ready-to-POST dicts).
    """

    assistant_text: str = ""
    model: str = ""
    session_id: str = ""
    duration_ms: int = 0
    tools: list[dict[str, Any]] = field(default_factory=list)
    # The last error the turn itself reported. A turn that failed WITH a reason
    # closes on that reason, not on a generic "no output" guess.
    error_message: str = ""


# Image MIME → file extension for a materialised tool_result image. The
# extension must round-trip through ``mimetypes.guess_type`` (the harvester
# re-derives the artifact's MIME from the filename), so keep these canonical.
_IMAGE_MIME_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}
_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _materialize_tool_result_images(
    session: BridgeSession, msg: ServerMessage,
) -> ServerMessage:
    """Write a tool_result's inline images to scratch, return msg sans bytes.

    The existing scratch harvester uploads the written files as conversation
    artifacts at turn end; the UI renders image-MIME artifacts inline. Doing it
    here keeps raw base64 OFF the WS frame and OUT of the persisted jsonb row
    (the bytes-in-jsonb crash this path replaces). Best-effort: a decode/write
    failure drops that one image but never breaks the turn — the placeholder
    content already stands in the transcript. When scratch is disabled
    (workspace mode) the bytes are simply dropped; the placeholder still
    renders. The ``images`` field is stripped unconditionally so it never
    reaches the WS or the durable row.
    """
    m: Any = msg
    images = m.get("images") or []
    scratch = session.scratch_dir
    log = session.log or logger
    if scratch and images:
        tuid = _FILENAME_UNSAFE_RE.sub("-", str(m.get("tool_use_id") or "tool"))
        for i, img in enumerate(images):
            ext = _IMAGE_MIME_EXT.get(img.get("media_type", ""), ".bin")
            try:
                raw = base64.b64decode(img.get("data_b64", ""), validate=True)
            except (binascii.Error, ValueError):
                log.warning("tool image %s/%d: invalid base64 — skipped", tuid, i)
                continue
            if not raw:
                continue
            try:
                Path(scratch, f"tool-image-{tuid}-{i}{ext}").write_bytes(raw)
            except OSError as exc:
                log.warning("tool image %s/%d write failed: %s", tuid, i, exc)
    cleaned = {k: v for k, v in m.items() if k != "images"}
    return cleaned  # type: ignore[return-value]


def _record_event(record: _TurnRecord, msg: ServerMessage) -> None:
    """Fold one streamed protocol message into the turn record.

    Reads fields defensively (``.get``): a malformed / partial event from the
    subprocess must never crash the turn — persistence is best-effort and the
    record simply keeps whatever it could extract.
    """
    m: Any = msg  # dynamic protocol union — read keys leniently
    if m["type"] == "session_started":
        record.model = m.get("model") or record.model
        record.session_id = m.get("session_id") or record.session_id
    elif m["type"] == "text_delta":
        record.assistant_text += m.get("text", "")
    elif m["type"] == "tool_start":
        record.tools.append({
            "role": "assistant",
            "kind": "tool_start",
            "payload": {
                "tool_use_id": m.get("tool_use_id", ""),
                "tool": m.get("tool", ""),
                "input": m.get("input", {}),
            },
        })
    elif m["type"] == "tool_result":
        # Drop an ORPHAN tool_result — one whose tool_start was never recorded.
        # The control-surface tools (AskUserQuestion / ExitPlanMode) are filtered
        # out of tool_start (they render as the question/plan card), but their
        # tool_result still arrives; recording it persists a phantom "1 tool call"
        # that shows on reload. A real tool always emits its tool_start first.
        tool_use_id = m.get("tool_use_id", "")
        has_start = any(
            t["kind"] == "tool_start" and t["payload"].get("tool_use_id") == tool_use_id
            for t in record.tools
        )
        if has_start:
            record.tools.append({
                "role": "assistant",
                "kind": "tool_result",
                "payload": {
                    "tool_use_id": tool_use_id,
                    "content": m.get("content", ""),
                    "is_error": m.get("is_error", False),
                },
            })
    elif m["type"] == "turn_complete":
        try:
            record.duration_ms = int(m.get("duration_ms", 0) or 0)
        except (TypeError, ValueError):
            record.duration_ms = 0
    elif m["type"] == "error":
        record.error_message = str(m.get("message") or "") or record.error_message


#: How this bridge's chat turns ended (RN-1.0, ``ai_council_shared.claude_cli_calls``). Made at
#: import, so every outcome is counted from 0 before the first turn; Prometheus reads it on the
#: bridge's own port (``chat_settings_http.METRICS_PATH``). The chat does not report who answered
#: (``init.model`` is the request's echo, ADR-207), so ``answered_by`` stays empty here.
_turn_meter = ClaudeCallMeter("claude-bridge")


def _count_turn(outcome: str, reason: str = "") -> None:
    """Count one chat turn's CLI call by how it ended."""
    environment = read_host_claude_settings().child_environment()
    _turn_meter.record(
        outcome, reason=reason, base_url=environment.get("ANTHROPIC_BASE_URL", ""),
    )


def _no_output_message(stderr_hint: str) -> str:
    """What a turn that printed nothing tells the person, naming stderr when there is some."""
    if stderr_hint:
        return f"Claude produced no response: {stderr_hint[:300]}"
    return (
        "Claude CLI exited with no output. "
        "Check on the server: "
        "1) `claude --version` works, "
        "2) `claude -p 'hi' --output-format stream-json` produces output, "
        "3) API key / auth is valid"
    )


def _service_user() -> str:
    """The OS user this bridge — and so every ``claude`` it spawns — runs as.

    ``#<uid>`` when the name cannot be resolved: ``sudo -u '#1000'`` accepts it,
    so the instruction built from it still works.
    """
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return f"#{os.getuid()}"


def _explain_dead_signin(
    session: BridgeSession, msg: ServerMessage,
) -> ServerMessage:
    """Give an error that means "the sign-in is dead" its cause and its owner.

    Applied to an error that arrives before any output — the only place a person
    reads why their turn failed. ``claude``'s own words stay first and unchanged;
    what is added is the bridge's evidence (``signin_problem``) and the one action
    that fixes it. Any other error passes through untouched: only the rule in
    ``oauth_health`` decides what counts as a dead credential, so this cannot drift
    from the retry logic that uses the same rule.
    """
    m: Any = msg
    text = str(m.get("message") or "")
    if not auth_failure_is_terminal(text):
        return msg
    cause = session.runner.signin_problem() if session.runner is not None else ""
    explained = dict(m)
    explained["message"] = signin_failure_message(
        text, cause, service_user=_service_user(),
    )
    # Same frame, one field rewritten: still the ErrorResponse it came in as.
    return cast("ServerMessage", explained)


class _IncrementalTurnPersister:
    """Persist a turn's assistant side row-by-row AS IT STREAMS.

    Replaces the old batch-at-turn-end write so a turn's partial answer becomes
    durable the instant it is produced — surviving navigation, reload, eviction
    and a bridge restart (contract invariant I1: durability-by-history). Text
    deltas are buffered and flushed as ONE ``assistant_text`` row on the next
    non-text event (or at finalize), mirroring the workspace persister
    (state-service ``record_prompt_events``) so we never write a row per token.

    A terminal row (``turn_complete`` or ``error``) is GUARANTEED on every exit
    path via ``finalize_success`` / ``finalize_error`` so a conversation never
    stays stuck on a non-terminal ``user_message`` — that stuck state is what
    refused ``Share`` with a permanent 409 (contract invariant I3).

    Every write is best-effort: a state-service blip degrades to "this row isn't
    saved", never a broken turn. ``terminal_written`` tracks a *successful*
    terminal write so a failed attempt is retried by a later ``finalize_*``.

    Persistence runs inline (awaited) in the stream loop, which serialises rows
    per conversation (the server assigns ``seq`` under a row lock, so concurrent
    appends would reorder). Phase 3 lifts this into the shared
    ``resumable-turn-stream`` core with a background writer queue.

    A message said into the turn (``chat_inbox``) enters the transcript when the
    CLI starts reading it: its ``user_message`` row is written then, and the rest
    of the turn is written under that message's id — so the answer that follows
    reads as the answer to it.
    """

    #: The turn's messages said and not yet read (``ActiveTurn.said``), set by the turn.
    said: dict[str, QueuedMessage] | None = None

    def __init__(
        self,
        outbox: PersistenceOutbox,
        conversation_id: str,
        writer: AuthInfo,
        prompt_request_id: str,
        log: Any,  # noqa: ANN401 — structlog BoundLogger | stdlib logger
        notify: Callable[[], None] | None = None,
        artifact_provider: Callable[[], Any] | None = None,
    ) -> None:
        # Rows are enqueued to the DURABLE outbox (fsync) rather than sent over
        # the network here — the OutboxWriter delivers them at-least-once with
        # retry, so a transient failure / bridge restart never loses a turn.
        self._outbox = outbox
        self._cid = conversation_id
        # Who every row is written as — tenant and role with the user (outbox docstring).
        self._writer = writer
        self._prid = prompt_request_id
        self._log = log
        self._notify = notify
        # Optional async callable that harvests + uploads any files the agent
        # produced and returns their attachment descriptors. Run ONCE, right
        # before the terminal turn_complete row, so the produced-downloads row
        # always PRECEDES the terminal (keeps the turn closing on a terminal
        # row — the Share / in-flight invariant).
        self._artifact_provider = artifact_provider
        self._artifacts_done = False
        self._turn_seq = 1  # user_message is turn_seq 0 (persisted separately)
        self._text = ""
        self._tool_starts: set[str] = set()
        self._model = ""
        # What the turn spent, as the runner reported it (``token_extractors``); unknown until it ends.
        self._tokens: dict[str, Any] = {"models": [], "reported": False}
        self._duration = 0
        self.terminal_written = False

    async def _append(
        self,
        *,
        role: str,
        kind: str,
        content: str = "",
        payload: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
    ) -> bool:
        """Durably enqueue one row; return whether it was recorded.

        ``False`` means the LOCAL durable write itself failed (e.g. disk full) —
        the only case we genuinely cannot guarantee saving, surfaced to the user.
        A gateway/network failure is NOT a failure here: the row is durably
        queued and the writer keeps retrying until delivered.
        """
        try:
            await self._outbox.enqueue(
                conversation_id=self._cid, user_id=self._writer.user_id,
                company_id=self._writer.company_id, writer_role=self._writer.role,
                role=role, kind=kind, content=content, payload=payload,
                attachments=attachments,
                prompt_request_id=self._prid, turn_seq=self._turn_seq,
            )
            self._turn_seq += 1
            if self._notify is not None:
                self._notify()
            return True
        except Exception as exc:  # noqa: BLE001 — durable-enqueue is best-effort
            self._log.warning("outbox enqueue failed (kind=%s): %s", kind, exc)
            return False

    async def _flush_text(self, *, interim: bool = False) -> None:
        """Write buffered text as one ``assistant_text`` row (if any).

        ``interim`` marks text the model said BEFORE it carried on working —
        the buffer is being flushed because a tool call, a tool result or a
        question is about to be recorded. The reader must not take that text
        for the answer: the UI renders it as activity beside the tool calls.
        Without the mark a preamble ("I'll start with the knowledge base")
        reads as the first sentence of the reply, and before the UI learned to
        separate segments it was even glued to it ("... tools.The answer:").
        """
        if not self._text:
            return
        text, self._text = self._text, ""
        await self._append(
            role="assistant", kind="assistant_text", content=text,
            payload={"interim": True} if interim else None,
        )

    async def on_event(self, msg: ServerMessage) -> None:
        """Fold one streamed protocol message into incremental persistence."""
        m: Any = msg  # dynamic protocol union — read keys leniently
        t = m["type"]
        if t == "session_started":
            self._model = m.get("model") or self._model
        elif t == "text_delta":
            self._text += m.get("text", "")
        elif t == "narration":
            await self._flush_then_append(
                kind="assistant_text", content=m.get("text", ""),
                payload={"interim": True, "narration": True},
            )
        elif t == "tool_start":
            await self._on_tool_start(m)
        elif t == "tool_result":
            await self._on_tool_result(m)
        elif t == "command_lifecycle":
            await self._take(m)
        elif t == "question_raised":
            await self._on_question(m)
        elif t == "turn_complete":
            await self._on_turn_complete(m)

    async def _flush_then_append(self, *, kind: str, payload: dict[str, Any], content: str = "") -> None:
        """Write the text said so far as a note, then this assistant row after it."""
        await self._flush_text(interim=True)
        await self._append(role="assistant", kind=kind, content=content, payload=payload)

    async def _on_tool_start(self, m: Any) -> None:  # noqa: ANN401 — dynamic protocol union
        self._tool_starts.add(m.get("tool_use_id", ""))
        await self._flush_then_append(kind="tool_start", payload={
            "tool_use_id": m.get("tool_use_id", ""),
            "tool": m.get("tool", ""),
            "input": m.get("input", {}),
        })

    async def _on_question(self, m: Any) -> None:  # noqa: ANN401 — dynamic protocol union
        """An AskUserQuestion / plan-escalation card, kept as a transcript row.

        A reconnecting tab recovers the pending question from history, so a mid-question
        reload can still surface and answer it (the parked turn survives on the bridge).
        """
        await self._flush_then_append(kind="question", payload={
            "question_id": m.get("question_id", ""),
            "question": m.get("question", ""),
        })

    async def _on_tool_result(self, m: Any) -> None:  # noqa: ANN401 — dynamic protocol union
        """Persist a tool result — unless it is an ORPHAN, with no recorded tool_start.

        Same rule as ``_record_event``: control-surface tools (AskUserQuestion /
        ExitPlanMode) emit a tool_result with no tool_start; persisting it shows a
        phantom "1 tool call" on reload.
        """
        tuid = m.get("tool_use_id", "")
        if tuid not in self._tool_starts:
            return
        await self._flush_text(interim=True)
        await self._append(
            role="assistant", kind="tool_result",
            payload={
                "tool_use_id": tuid,
                "content": m.get("content", ""),
                "is_error": m.get("is_error", False),
            },
        )

    async def _take(self, m: Any) -> None:  # noqa: ANN401 — dynamic protocol union
        """The CLI started reading a message said into this turn: it joins the transcript here.

        What was said before it is a finished thought (often the whole answer to the
        message before), so it is flushed as text, not as activity.
        """
        if m.get("state") != "started" or self.said is None:
            return
        queued = self.said.pop(str(m.get("command_uuid") or ""), None)
        if queued is None:
            return
        await self._flush_text()
        self._prid, self._turn_seq = queued.prompt_request_id, 0
        await self._append(
            role="user", kind="user_message", content=queued.content,
            attachments=queued.descriptors or None,
        )

    async def _on_turn_complete(self, m: Any) -> None:  # noqa: ANN401 — dynamic protocol union
        """Keep the turn's tokens and duration, then write its terminal row."""
        usage = m.get("usage")
        if isinstance(usage, dict):
            self._tokens = usage
        try:
            self._duration = int(m.get("duration_ms", 0) or 0)
        except (TypeError, ValueError):
            self._duration = 0
        await self._flush_text()
        await self._write_turn_complete()

    async def persist_answer(self, question_id: str, answer: str) -> None:
        """Persist the human's answer to a parked question as a transcript row.

        Written through THIS persister (not a side path) so ``turn_seq`` stays
        monotonic with the rest of the turn. Called when an ``answer_question``
        resolves a parked question — BEFORE the model is unblocked, so the turn
        task isn't appending concurrently (no ``turn_seq`` race). Flips the in-
        flight ``question`` row to answered so the poll stops showing the card.
        """
        await self._flush_text(interim=True)
        await self._append(
            role="user", kind="question_answered", content=answer,
            payload={"question_id": question_id},
        )

    async def _maybe_persist_artifacts(self) -> None:
        """Harvest produced files and persist them as an assistant row (once).

        Runs from :meth:`_write_turn_complete` — the single chokepoint before a
        ``turn_complete`` is written — so the produced-downloads row ALWAYS
        precedes the terminal row, on every success path. Reuses
        ``assistant_text`` kind (empty content; the UI renders the download
        chips from ``attachments``). Best-effort: a harvest/upload failure is
        logged and the turn still completes without chips.
        """
        if self._artifacts_done or self._artifact_provider is None:
            return
        self._artifacts_done = True
        try:
            refs = await self._artifact_provider()
        except Exception as exc:  # noqa: BLE001 — harvest is best-effort
            self._log.warning("artifact harvest failed: %s", exc)
            return
        if refs:
            await self._flush_text()
            await self._append(
                role="assistant", kind="assistant_text", content="",
                attachments=refs,
            )

    async def _write_turn_complete(self) -> None:
        if self.terminal_written:
            return
        # Produced-downloads row first, so turn_complete stays the LAST row.
        await self._maybe_persist_artifacts()
        self.terminal_written = await self._append(
            role="system", kind="turn_complete",
            payload={
                "model": self._model,
                "tokens": self._tokens,
                "duration_ms": self._duration,
            },
        )

    async def finalize_success(self) -> None:
        """Ensure buffered text is flushed and a terminal row exists."""
        await self._flush_text()
        await self._write_turn_complete()

    async def finalize_error(self, message: str) -> None:
        """Persist any partial text + a terminal ``error`` row (if none yet).

        Called on the exception / no-output / cancellation paths so a failed or
        interrupted turn always closes with a terminal row.
        """
        await self._flush_text()
        if self.terminal_written:
            return
        self.terminal_written = await self._append(
            role="system", kind="error", content=message,
        )


async def _decline_parked(parked: dict[str, _ParkedQuestion], session: BridgeSession) -> None:
    """The person wrote a message instead of answering the session's open question.

    The question is closed as left unanswered — written down, so the card does not
    come back — and the turn goes on to read what they wrote. Waiting on the card
    would hold the message behind a question the person has moved past.
    """
    for qid in [q for q, p in parked.items() if p.session is session]:
        with contextlib.suppress(Exception):
            await parked.pop(qid).persister.persist_answer(qid, "")
    if session.runner is not None:
        session.runner.resolve_pending_questions("")


# What the person reads for each cancel verdict. Kept beside the enum rather than
# inline at the call site so the three stay comparable: the whole point of the
# type is that "unconfirmed" must not read like a success.
_CANCEL_ACK_MESSAGES: dict[CancelOutcome, str] = {
    CancelOutcome.STOPPED: "Response stopped.",
    CancelOutcome.NOTHING_TO_STOP: "There was no running response to stop.",
    CancelOutcome.UNCONFIRMED: (
        "Stop was requested but could not be confirmed — the assistant may "
        "still be working. Anything further it produces will still appear here."
    ),
}


def _describe_offer(reader: Callable[[], ChatModelOffer]) -> str:
    """One line for the start-up log: the default model and where the list came from.

    A malformed host file must not stop the bridge from starting — the settings page
    and every turn already report that refusal where it matters — so this answers
    with the reason instead of raising.
    """
    try:
        offer = reader()
    except ChatModelsSettingError as exc:
        return f"unreadable: {exc}"
    return f"{offer.default} (from {offer.source})"


class _ChatModelUnavailableError(Exception):
    """The project's chat model cannot be run, and the person must be told why.

    Carries the client-facing code (``chat_model_unusable`` / ``chat_settings_unreadable``)
    beside the sentence, so the UI can branch on the kind and show the server's words.
    """

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _log_startup(settings: BridgeSettings, offer_reader: Callable[[], ChatModelOffer]) -> None:
    """Say what this bridge runs on, so a misconfigured stand is visible in the log."""
    logger.info(
        "Starting Claude bridge",
        host=settings.host,
        port=settings.port,
        # The endpoint every chat's claude dials — the bridge's own setting,
        # never the host's ~/.claude.json registration (ADR-090, 2026-10-01).
        mcp_endpoint=(settings.mcp_server_url if settings.council_mcp else "off"),
        # Say which regime is in force, so "chat rejects everything for my
        # region" and "this stack does not call Anthropic at all" are
        # distinguishable from the log rather than from the source.
        region_check=("enforced" if region_check_applies() else "not applicable"),
        anthropic_base_url=os.environ.get("ANTHROPIC_BASE_URL", ""),
        # Which model a project runs is its own setting; this line says where the
        # list of models comes from, and what a project that chose nothing gets.
        chat_models=_describe_offer(offer_reader),
    )


class BridgeServer:
    """WebSocket server that bridges UI to Claude Code CLI."""

    def __init__(self, settings: BridgeSettings) -> None:
        self._settings = settings
        self._trusted_networks = parse_trusted_networks(settings.trusted_proxy_networks)
        self._resolver = ProjectResolver(
            api_gateway_url=settings.api_gateway_url,
            jwt_secret=settings.jwt_secret,
            projects_docker_prefix=settings.projects_docker_prefix,
            projects_host_dir=settings.projects_host_dir,
            clones_host_dir=settings.clones_host_dir,
            views_dir=settings.bridge_views_dir,
        )
        # ADR-050 / ADR-051: the chat's posture (analyst / operator) comes from the user's
        # RBAC grants, and its readable checkouts from the project's friendships.
        # Both are asked of the gateway with the USER's token at session
        # registration — the session manager holds no token and does no authz.
        self._permissions = PermissionsClient(settings.api_gateway_url)
        self._friends = FriendlyProjectsClient(settings.api_gateway_url, self._resolver)
        # Which model each project's AI chat runs (Settings → AI chat). The choice
        # lives in the project's settings blob; the offer lives in THIS host's CLI
        # configuration. The same client serves the settings page's HTTP read and
        # the pre-turn read, so the two cannot disagree about where the blob is.
        self._chat_settings = ChatSettingsClient(settings.api_gateway_url)
        self._chat_settings_http = ChatSettingsHttp(
            api_gateway_url=settings.api_gateway_url,
            jwt_secret=settings.jwt_secret,
            client=self._chat_settings,
        )
        # Conversation persistence (migration 025) — read/write transcript
        # rows via the api-gateway AS THE USER (the bridge mints its own token
        # per write, see _mint_persistence_token).
        self._conversations = ConversationClient(api_gateway_url=settings.api_gateway_url)
        # Durable persistence outbox + background writer: rows are enqueued
        # (fsync) here and delivered at-least-once with retry, so a transient
        # gateway failure / bridge restart never loses a turn. The writer task
        # is started in serve(); recovery of any backlog is automatic.
        self._outbox = PersistenceOutbox(settings.wal_path)
        self._outbox_writer = OutboxWriter(
            self._outbox,
            self._deliver_outbox_record,
            on_drop=self._on_outbox_drop,
            on_quarantine=self._on_outbox_quarantine,
            log=logger,
            quarantine_after=settings.outbox_quarantine_after,
        )
        self._outbox_writer_task: asyncio.Task[None] | None = None
        # conversation_id → claude session id to ``--resume`` (else the transcript is replayed). In
        # memory on purpose: the id is host- and process-local (``~/.claude``), stale anywhere else.
        self._conversation_sessions: dict[str, str] = {}
        self._session_manager = SessionManager(settings)
        # Per-conversation replay buffer + fan-out (resumable_turn_stream, ADR-043). Process-global, so
        # a turn outlives its socket and a reconnecting one replays and continues it (``resume_stream``).
        self._turn_hub = ReplayHub()
        # Parked AskUserQuestion turns, keyed by question_id — routed by id, so a
        # reconnected tab can answer one whose own session is gone.
        self._parked: dict[str, _ParkedQuestion] = {}
        # Turns belong to conversations (turn_lifecycle); messages waiting for one, to the inbox.
        self._turns = TurnRegistry(self._session_manager, self._session_has_parked, self._abandon_parked)
        notify, staged = self._outbox_writer.notify, settings.attachments_dir
        self._inbox = ChatInbox(self._turns, self._outbox, notify, self._start_turn, staged)

    def _session_has_parked(self, session: BridgeSession) -> bool:
        """True if a turn on this session is parked awaiting a human answer."""
        return any(p.session is session for p in self._parked.values())

    async def handler(self, ws: ServerConnection) -> None:
        """Handle a single WebSocket connection."""
        ws_id = str(uuid.uuid4())
        peer_ip = ws.remote_address[0] if ws.remote_address else "unknown"
        forwarded_for: str | None = None
        if ws.request is not None:
            forwarded_for = ws.request.headers.get("X-Forwarded-For")
        remote_ip = extract_client_ip(peer_ip, forwarded_for, self._trusted_networks)
        log = logger.bind(ws_id=ws_id, remote_ip=remote_ip)

        # Track connection immediately (before auth) for per-IP limiting
        self._session_manager.track_connection(remote_ip)
        sockets: SocketSessions | None = None

        try:
            # Step 1: Check per-IP connection limit
            if self._session_manager.is_ip_at_limit(
                remote_ip, self._settings.max_connections_per_ip,
            ):
                log.warning("Per-IP connection limit reached")
                await send_error(ws, "Too many connections from this IP", "ip_limit")
                return

            # Step 2: Wait for auth message (configurable timeout)
            try:
                raw = await asyncio.wait_for(
                    ws.recv(), timeout=self._settings.auth_timeout_seconds,
                )
            except TimeoutError:
                log.warning("Auth timeout")
                await send_error(ws, "Authentication timeout", "auth_timeout")
                return

            # Websockets `recv()` returns ``Data = str | bytes``; the parser
            # consumes JSON text — decode bytes once at the boundary.
            raw_text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            msg = parse_client_message(raw_text)
            if msg["type"] != "auth":
                await send_error(ws, "First message must be auth", "auth_required")
                return

            # Step 3: Validate JWT
            try:
                auth = validate_jwt(msg["token"], self._settings.jwt_secret)
            except ValueError as exc:
                log.warning("Auth failed", reason=str(exc))
                await send_error(ws, str(exc), "auth_failed")
                return

            log = log.bind(user_id=auth.user_id, user=auth.email)

            # Step 4: Resolve project (pass user token for API auth)
            try:
                project = await self._resolver.resolve(msg["project_id"], user_token=msg["token"])
            except ProjectNotAnalyzedError as exc:
                # Forge project with no checkout yet — actionable, not an error:
                # the UI renders a "run analysis to enable AI Chat" empty-state.
                await send_error(ws, str(exc), "needs_analysis")
                return
            except ValueError as exc:
                await send_error(ws, str(exc), "invalid_project")
                return

            log = log.bind(project=project.project_name)

            # Step 4b: May this person open the chat, and under which profile (ADR-120)?
            # Unlike the friendly checkouts below, this cannot degrade: a chat nobody
            # could verify the caller may read is not opened, and a lookup that failed
            # is said to be a hiccup rather than a missing grant.
            access = await self._permissions.chat_access(
                msg["token"], auth.user_id, project.project_id,
                is_owner=_owns(project, auth.user_id),
            )
            if access is None:
                await send_error(ws, _ACCESS_UNREADABLE, "permissions_unavailable")
                return
            if not access.view:
                await send_error(ws, _NO_VIEW, "forbidden")
                return
            # The model this project's chat runs (Settings → AI chat). Checked before
            # the session opens so a project whose choice this installation no longer
            # offers is told here — with a sentence naming the setting — instead of
            # after the person has typed a message.
            try:
                await self._resolve_chat_model(project.project_id, msg["token"])
            except _ChatModelUnavailableError as exc:
                await send_error(ws, str(exc), exc.code)
                return
            profile = access.profile
            # The readable checkouts need the caller's token too, and fail EMPTY rather
            # than refusing the session: a missing friend must not break the chat.
            friendly = await self._friends.resolve(project.project_id, msg["token"])

            # Step 5: Register session.
            # register() performs dedup + per-user LRU eviction BEFORE the
            # global capacity check — pre-checking here would reject users
            # who would otherwise succeed after eviction frees a slot.
            try:
                session = await self._session_manager.register(
                    ws_id, auth, project, remote_ip=remote_ip, log=log, ws=ws,
                    profile=profile, friendly=friendly,
                )
            except RuntimeError as exc:
                log.warning("Session registration refused", reason=str(exc))
                await send_error(ws, str(exc), "at_capacity")
                return
            sockets = SocketSessions(
                session, busy=self._turns.has_live_turn,
                may_add=lambda: len(self._session_manager.sessions_for_user(auth.user_id))
                < self._settings.max_sessions_per_user,
                open_session=lambda sid: self._session_manager.register(
                    sid, auth, project, remote_ip=remote_ip, log=log, ws=ws,
                    profile=profile, friendly=friendly,
                ),
            )

            # Step 6: Send session init
            await ws.send(serialize_server_message(
                SessionInitResponse(type="session_init", project_name=project.project_name)
            ))

            log.info("Session initialized")

            # Step 7a: Application-level heartbeat.
            #
            # The websockets library negotiates WS-protocol ping/pong by
            # default (`ping_interval=20`), but those are control frames
            # — some browsers, intermediate proxies, and split-tunnel
            # VPNs don't reset their "no payload seen" idle timer on
            # them, which silently drops the connection after 30–60s of
            # quiet between turns.  Workspace task_ws already runs an
            # identical 10s app heartbeat for the same reason
            # (`workspace-ws-keepalive-uvicorn-ping-interval-15-ping-timeout-30-safari-friendly`);
            # mirroring it here closes the legacy chat's parity gap.
            #
            # The frontend ignores unknown server message types via the
            # default fall-through in `use-claude-ws.ts::handleMessageRef`,
            # so no UI change is required for the ping itself.
            heartbeat_task = asyncio.create_task(_app_heartbeat(ws))

            # The in-flight turn runs as a BACKGROUND task, not inline: a
            # control-protocol turn can park mid-stream awaiting the human's
            # AskUserQuestion answer, and that answer arrives as a SEPARATE
            # ``answer_question`` frame the message loop must be free to read.
            # Awaiting the turn inline would block the loop and deadlock the
            # question. The turn's lifetime belongs to its conversation
            # (`self._turns`), not to this socket — see turn_lifecycle.
            resume_tasks: set[asyncio.Task[None]] = set()

            try:
                # Step 7b: Message loop
                async for raw_msg in ws:
                    try:
                        raw_msg_text = (
                            raw_msg.decode("utf-8")
                            if isinstance(raw_msg, bytes)
                            else raw_msg
                        )
                        msg = parse_client_message(raw_msg_text)
                    except ValueError as exc:
                        await send_error(ws, str(exc), "invalid_message")
                        continue

                    sockets.touch()

                    if msg["type"] == "user_message":
                        # A new turn — or, when the conversation's turn is running, a
                        # message said into it or waiting as the next one. Nothing is stopped.
                        await self._route_user_message(ws, sockets, msg)
                    elif msg["type"] == "resume_stream":
                        # Re-attach this socket to the conversation's in-flight
                        # turn: replay the buffer + stream the continuation. A
                        # no-op (immediate EOF) when nothing is in flight.
                        task = asyncio.create_task(
                            self._drain_resume_to_ws(ws, msg["conversation_id"]),
                        )
                        resume_tasks.add(task)
                        task.add_done_callback(resume_tasks.discard)
                    elif msg["type"] == "clear_session":
                        self._session_manager.clear_claude_session(ws_id)
                    elif msg["type"] == "cancel":
                        # Unblock a question-parked turn, then interrupt claude;
                        # the turn task unwinds and persists its partial answer.
                        #
                        # The verdict travels BACK. Previously this branch was
                        # silent — and silent on two different facts at once: a
                        # missing runner returned nothing, and a cancel the CLI
                        # never read also returned nothing. The client could only
                        # assume success, so it cleared its streaming state while
                        # the turn kept running.
                        await self._handle_cancel(ws, sockets, msg)
                    elif msg["type"] == "answer_question" and session.runner:
                        # The user answered an AskUserQuestion the model raised
                        # mid-turn: route it to the control-protocol session,
                        # which unblocks the awaiting can_use_tool and lets the
                        # turn continue. No-op (logged) if the runner has no
                        # question router or the id is unknown / already answered.
                        await self._handle_answer_question(session, msg)
            finally:
                for resume_task in list(resume_tasks):
                    resume_task.cancel()
                if resume_tasks:
                    await asyncio.gather(*resume_tasks, return_exceptions=True)
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await heartbeat_task

        except websockets.exceptions.ConnectionClosed:
            log.info("Connection closed")
        except Exception:
            log.exception("Unexpected error in handler")
        finally:
            self._session_manager.release_connection(remote_ip)
            await self._release_socket(ws_id, sockets, log)

    async def _release_socket(
        self, ws_id: str, sockets: SocketSessions | None, log: Any,  # noqa: ANN401 — structlog logger
    ) -> None:
        """The socket is gone; its turns are not.

        A session with a live turn stays registered until that turn ends — the
        runner's watchdog or the idle sweep bound it from here, never the page
        having been left (defect 2026-11-09) — so the answer stays reachable, and a
        question it raises later is answerable from a reconnected tab. The rest go.
        A socket that never registered (auth or capacity refused) still frees its id.
        """
        if sockets is None:
            await self._session_manager.unregister(ws_id)
            return
        for session in sockets:
            if self._turns.detach_session(session):
                log.info("Socket closed with a turn running — letting it finish", ws_id=session.session_id)
            else:
                await self._session_manager.unregister(session.session_id)

    async def _drain_resume_to_ws(
        self, ws: ServerConnection, conversation_id: str,
    ) -> None:
        """Replay a conversation's in-flight turn to a (re)connected socket and
        stream its continuation until the turn ends (hub EOF).

        Subscribes to the per-conversation replay hub: the queue is SEEDED with
        the turn's buffered events (so a reconnecting tab catches up on what it
        missed), then receives the live fan-out. Returns immediately (one-shot
        EOF) when no turn is in flight for the conversation. Stops on a dead
        socket; always releases its subscription.
        """
        # No-op when nothing is in flight AND nothing has completed for this
        # conversation: ``subscribe`` returns a clean EOF for a completed turn,
        # but a live (blocking) queue for a never-seen key — short-circuit so a
        # resume on an idle conversation returns immediately instead of parking.
        if (
            not self._turn_hub.is_active(conversation_id)
            and not self._turn_hub.is_completed(conversation_id)
        ):
            return
        queue = self._turn_hub.subscribe(conversation_id)
        try:
            while True:
                item = await queue.get()
                if item is EOF:
                    return
                try:
                    await ws.send(turn_frame(item, conversation_id))
                except Exception:  # noqa: BLE001 — socket gone; stop draining
                    return
        finally:
            self._turn_hub.release(conversation_id, queue)

    async def _run_turn_task(
        self,
        ws: ServerConnection,
        session: BridgeSession,
        msg: UserMessageMessage,
    ) -> None:
        """Background-task body for one user turn.

        ``_handle_user_message`` already surfaces turn errors to the UI and
        persists what it can; this wrapper only makes a crash in the detached
        task visible (a bare ``create_task`` would swallow it into a never-awaited
        exception). Cancellation — a stop that outlived its grace, a shutdown, an
        expired session — propagates: the turn writes its own terminal row. Either
        way the messages that waited for the turn are dealt with (``ChatInbox.after_turn``).
        """
        try:
            await self._handle_user_message(ws, session, msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            (session.log or logger).exception("chat turn task crashed")
        finally:
            conversation_id = (msg.get("conversation_id") or "").strip()
            await asyncio.shield(self._inbox.after_turn(session, conversation_id))

    def _start_turn(self, ws: ServerConnection, session: BridgeSession, msg: UserMessageMessage) -> None:
        """Run ``msg`` as its conversation's turn on ``session``, owned by the conversation."""
        task = asyncio.create_task(self._run_turn_task(ws, session, msg))
        self._turns.start((msg.get("conversation_id") or "").strip(), session, task)

    async def _route_user_message(
        self, ws: ServerConnection, sockets: SocketSessions, msg: UserMessageMessage,
    ) -> None:
        """Run a message as a turn — or, when its conversation is busy, hand it to that conversation.

        No turn is stopped for a newer message: the newer one is said into the running turn or
        waits behind the messages already waiting (``ChatInbox``), as in a workspace task. A
        conversation with nothing running gets a free session of this socket, so another
        conversation's answer on the same tab keeps running.
        """
        conversation_id = (msg.get("conversation_id") or "").strip()
        session = None if self._inbox.busy(conversation_id) else await sockets.free_session()
        # Opening a session awaits: another tab may have started this conversation meanwhile.
        if self._inbox.busy(conversation_id):
            await self._join_busy_conversation(ws, sockets, msg)
        elif session is None:
            await send_warning(ws, _TOO_MANY_TURNS, "too_many_turns", conversation_id)
        else:
            self._start_turn(ws, session, msg)

    async def _join_busy_conversation(
        self, ws: ServerConnection, sockets: SocketSessions, msg: UserMessageMessage,
    ) -> None:
        """Take a message for a conversation whose turn runs or has messages waiting for one.

        It is acknowledged only once it is written down. An open question of the running turn
        is closed as unanswered: the person wrote instead of answering, and the turn must go
        on to read what they wrote.
        """
        conversation_id = (msg.get("conversation_id") or "").strip()
        if self._inbox.owner(conversation_id) != sockets.primary.auth.user_id:
            await send_error(ws, _NOT_YOURS, "forbidden", conversation_id)
            return
        if await self._message_refusal(ws, sockets.primary, msg):
            return
        frame = cast("UserMessageMessage", {**msg, "prompt_request_id": str(uuid.uuid4())})
        queued = QueuedMessage(frame, ws, sockets.primary.auth)
        if not await self._inbox.keep(conversation_id, queued):
            await send_error(ws, _NOT_KEPT, "not_kept", conversation_id)
            return
        ack = PromptRequestIdResponse(type="prompt_request_id", prompt_request_id=queued.prompt_request_id, queued=True)
        await send_frame(ws, ack, conversation_id)
        if (live := self._turns.live_for_conversation(conversation_id)) is not None:
            await _decline_parked(self._parked, live.session)
        await self._inbox.deliver(conversation_id, queued, sockets)

    async def _message_refusal(
        self, ws: ServerConnection, session: BridgeSession, msg: UserMessageMessage,
    ) -> bool:
        """Refuse a message that cannot be taken at all; True when it was refused, and said why.

        Empty and oversize prompts are client-side validation problems, not assistant
        failures: warnings, so the composer keeps the text. ``chat:edit`` is decided
        HERE (ADR-120): a turn runs `claude` on the host and persists through an outbox
        the gateway cannot refuse. Asked per message (cached briefly), so a grant
        withdrawn mid-session stops the next one.
        """
        content = msg.get("content", "")
        conversation_id = (msg.get("conversation_id") or "").strip()
        if not content or len(content) > self._settings.max_message_length:
            warning = (
                ("Empty message", "empty_message") if not content else
                (f"Message too long ({len(content)} > {self._settings.max_message_length})", "message_too_long")
            )
            await send_warning(ws, *warning, conversation_id)
            return True
        access = await self._permissions.chat_access(
            self._token_as(session.auth), session.auth.user_id, session.project.project_id,
            is_owner=_owns(session.project, session.auth.user_id),
        )
        if access is None or not access.edit:
            refusal = (_ACCESS_UNREADABLE, "permissions_unavailable") if access is None else (_NO_EDIT, "forbidden")
            await send_error(ws, *refusal, conversation_id)
            return True
        return False

    async def _turn_refusal(
        self, ws: ServerConnection, session: BridgeSession, msg: UserMessageMessage,
    ) -> str | None:
        """Refuse a turn that cannot run, saying why; otherwise the model it runs.

        The model is the project's choice (Settings → AI chat), read per turn so a choice
        saved a second ago applies now and a stale one cannot start `claude`. The region
        check enforces ANTHROPIC's regional terms, so it applies only where a request of
        ours reaches Anthropic (``region_check_applies``).
        """
        conversation_id = (msg.get("conversation_id") or "").strip()
        if await self._message_refusal(ws, session, msg):
            return None
        if not conversation_id:
            await send_error(ws, "conversation_id is required", "no_conversation")
            return None
        try:
            chat_model = await self._resolve_chat_model(session.project.project_id, self._token_as(session.auth))
        except _ChatModelUnavailableError as exc:
            await send_error(ws, str(exc), exc.code, conversation_id)
            return None
        geo = await check_region() if region_check_applies() else None
        if geo is not None and not geo.allowed:
            await send_error(ws, geo.reason, "geo_restricted", conversation_id)
            return None
        if session.runner is None:
            await send_error(ws, "Session not initialized", "no_runner", conversation_id)
            return None
        return chat_model

    async def _handle_user_message(
        self,
        ws: ServerConnection,
        session: BridgeSession,
        msg: UserMessageMessage,
    ) -> None:
        """Persist + replay a conversation turn, streaming the response.

        Flow (migration 025 — we own context, no Claude ``--resume``):
          1. load the prior transcript for this conversation,
          2. persist the user message,
          3. replay ``prior history + this turn`` into a fresh prompt,
          4. stream Claude's output to the WS while recording it,
          5. persist the assistant side of the turn.

        Every persistence call is best-effort: a state-service blip degrades
        to "live chat works, this turn isn't saved", never a broken reply.
        """
        chat_model = await self._turn_refusal(ws, session, msg)
        if chat_model is None or session.runner is None:
            return
        content = msg.get("content", "")
        conversation_id = (msg.get("conversation_id") or "").strip()

        # Cancel any active subprocess before starting a new one
        if session.runner.is_running:
            await session.runner.cancel()

        attachments_data = msg.get("attachments")

        # Persistence authenticates to api-gateway with a token the bridge mints
        # itself for the connect-validated identity (see _mint_persistence_token),
        # NOT the browser token in the frame — so a stale/expired client token
        # can never 401 the persisted history (the 2026-05-31 / 2026-06-29 bugs).
        # A message that waited for a turn runs under the id its echo already has.
        prompt_request_id = msg.get("prompt_request_id") or str(uuid.uuid4())
        log = session.log or logger

        # 1. Persist the user message first (durable; best-effort).
        persist_ok = await enqueue_row(self._outbox, session.auth, Row(
            conversation_id, prompt_request_id, "user", "user_message", content,
            attachment_descriptors(attachments_data),
        ))
        self._outbox_writer.notify()

        # Incremental persister: writes the assistant side row-by-row as it
        # streams (so a partial answer is durable immediately) and GUARANTEES a
        # terminal row on every exit path below (success / error / no-output /
        # cancellation) so the conversation never stays stuck on a non-terminal
        # ``user_message`` — the state that refused Share with a permanent 409.
        # Rows are durably enqueued; the OutboxWriter delivers them at-least-once.
        persister = _IncrementalTurnPersister(
            self._outbox, conversation_id, session.auth,
            prompt_request_id, log, notify=self._outbox_writer.notify,
            # Harvest agent-written scratch files into downloadable artifacts
            # right before the terminal row (see _maybe_persist_artifacts).
            artifact_provider=lambda: self._harvest_and_upload_artifacts(
                session, conversation_id,
            ),
        )
        persister.said = self._turns.said_into(session)

        # Activate the conversation's replay buffer BEFORE streaming so every
        # event is captured for a reconnecting socket to replay; tell the client
        # the turn id so it can correlate a resumed stream (parity with the
        # workspace transport).
        self._turn_hub.activate(conversation_id)
        await send_frame(ws, PromptRequestIdResponse(
            type="prompt_request_id", prompt_request_id=prompt_request_id,
        ), conversation_id)

        # 2. Run the turn. Context strategy:
        #   * Interactive (control-protocol chat): ALWAYS replay. Each turn is a
        #     fresh, one-shot control-protocol process (it has to be — one runner
        #     serves many conversations), so a per-conversation ``--resume`` buys
        #     no warm process yet reintroduces stale-resume fragility; the
        #     stateless replay transcript is the reliable context source. The
        #     control channel is what adds the AskUserQuestion human surface.
        #   * Legacy chat: hybrid — fast path (--resume the warm claude session
        #     for this conversation, send only the new message; cache-warm) with
        #     a replay fallback on first turn / fork / import / stale session.
        claude_session_id = (
            None
            if session.runner.interactive
            else self._conversation_sessions.get(conversation_id)
        )
        record = _TurnRecord()
        load_ok = True
        try:
            # Inside the turn: an attachment that cannot be staged ends it on an error row naming why.
            attachment_paths = save_attachments(attachments_data, self._settings.attachments_dir)
            if claude_session_id:
                has_output, stale = await self._run_claude_and_stream(
                    ws, session,
                    message=content,
                    project_path=session.project.project_path,
                    attachment_paths=attachment_paths or None,
                    record=record,
                    session_id=claude_session_id,
                    model=chat_model,
                    replay_mode=False,
                    self_heal=True,
                    persister=persister,
                    conversation_id=conversation_id,
                )
                if stale or not has_output:
                    # Stale session — drop it and fall back to a replay turn. A
                    # stale --resume errors BEFORE any real output, so the
                    # persister wrote nothing for that attempt; the replay reuses
                    # it and persists fresh from turn_seq 1.
                    self._conversation_sessions.pop(conversation_id, None)
                    with contextlib.suppress(Exception):
                        await session.runner.cancel()
                    record = _TurnRecord()
                    has_output, load_ok = await self._replay_turn(
                        ws, session, conversation_id, content,
                        attachment_paths, record, model=chat_model, persister=persister,
                    )
            else:
                has_output, load_ok = await self._replay_turn(
                    ws, session, conversation_id, content,
                    attachment_paths, record, model=chat_model, persister=persister,
                )
        except asyncio.CancelledError:
            # The task was hard-cancelled (a stop that outlived its grace, a
            # bridge shutdown, an expired session). Whoever stopped it recorded
            # WHY on the session; the terminal row names that cause. Persist the
            # partial answer + the terminal so the conversation isn't left stuck
            # non-terminal, then propagate — shield the persist from the SAME
            # cancellation so it still lands (it runs detached if we are cancelled).
            reason = session.turn_stop_reason or "the server stopped the turn"
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(
                    persister.finalize_error(interrupted_message(reason)),
                )
            # Retire the replay buffer AFTER the terminal is persisted (I2): a
            # resuming socket then gets a clean EOF, history holds the terminal.
            self._turn_hub.close(conversation_id)
            raise
        except Exception as exc:
            log.error("Error during Claude run", error=str(exc))
            _count_turn("cli_failed", f"Claude error: {exc}")
            await send_error(ws, f"Claude error: {exc}", "process_failed", conversation_id)
            await persister.finalize_error(f"Claude error: {exc}")
            self._turn_hub.close(conversation_id)
            return

        # Surface a silent persistence/load failure (e.g. expired token) instead
        # of letting the chat look fine while nothing is saved and replay breaks.
        if not load_ok or not persist_ok:
            await send_warning(
                ws,
                "Chat history isn't being saved (your session may have "
                "expired). Reload the page to restore persistence.",
                "history_unsaved", conversation_id,
            )

        if not has_output and record.error_message:
            _count_turn("error_result", record.error_message)
            # The turn already told the person why it failed — that frame went
            # out live, and its reason is the terminal. A second, generic "no
            # output" error here used to replace it on screen AND in history
            # (prod 2026-09-18: a dead sign-in reported as "check claude --version").
            log.error(
                "Claude turn failed before any output",
                error=record.error_message[:500],
                stderr=(session.runner.last_stderr[:500] if session.runner else "") or "(empty)",
            )
            await persister.finalize_error(record.error_message)
            self._turn_hub.close(conversation_id)
            return

        if not has_output:
            stderr_hint = session.runner.last_stderr if session.runner else ""
            if session.turn_stop_reason:
                # Nothing came out because we stopped it — not because the CLI
                # is broken. Say what stopped it, not "check claude --version".
                error_msg = interrupted_message(session.turn_stop_reason)
            else:
                error_msg = _no_output_message(stderr_hint)
            _count_turn("cli_failed", error_msg)
            log.error(
                "Claude produced no output",
                stderr=stderr_hint[:500] if stderr_hint else "(empty)",
            )
            await send_error(ws, error_msg, "no_output", conversation_id)
            await persister.finalize_error(error_msg)
            self._turn_hub.close(conversation_id)
            return

        self._remember_claude_session(session, conversation_id, record.session_id)

        # 4. Terminalise the assistant side: flush any trailing text and write a
        #    turn_complete row if the runner never emitted one. The bulk of the
        #    rows (text/tools/turn_complete) were already persisted incrementally
        #    as they streamed. Any agent-produced scratch files are harvested +
        #    attached as a row right before turn_complete (artifact_provider →
        #    _maybe_persist_artifacts), so the turn still ends on a terminal row.
        _count_turn("answered")
        await persister.finalize_success()
        # Terminal persisted → retire the replay buffer + EOF resumed subscribers.
        self._turn_hub.close(conversation_id)

    def _remember_claude_session(
        self, session: BridgeSession, conversation_id: str, claude_session_id: str,
    ) -> None:
        """Remember the claude session so the NEXT turn takes the resume fast path.

        pop+reinsert keeps insertion order ~= recency (LRU); evict the oldest
        beyond a soft cap so the map can't grow without bound. Interactive
        (control-protocol chat) replays every turn — it never reads this map,
        so it is not grown.
        """
        if not claude_session_id or session.runner is None or session.runner.interactive:
            return
        self._conversation_sessions.pop(conversation_id, None)
        self._conversation_sessions[conversation_id] = claude_session_id
        while len(self._conversation_sessions) > 2000:
            self._conversation_sessions.pop(next(iter(self._conversation_sessions)), None)

    def _abandon_parked(self, session: BridgeSession) -> None:
        """Drop this session's parked-question entries when its turn is abandoned
        (user ``cancel`` / a new message superseding it). MUST run wherever the
        question is resolved-empty outside the normal answer path, else a stale
        entry would falsely keep the session alive on close (_session_has_parked).
        """
        for qid in [q for q, p in self._parked.items() if p.session is session]:
            self._parked.pop(qid, None)

    def _prune_parked(self) -> None:
        """Drop parked-question entries whose owning session is gone.

        A parked session that is never answered is removed by the idle sweep
        (``cleanup_stale`` → ``unregister``); this reconciles the registry so
        such entries don't accumulate. Cheap O(n) — n is the count of currently
        unanswered questions — and called only on a new question / answer.
        """
        dead = [
            qid for qid, p in self._parked.items()
            if self._session_manager.get(p.session.session_id) is None
        ]
        for qid in dead:
            self._parked.pop(qid, None)

    async def _handle_answer_question(
        self,
        session: BridgeSession,
        msg: AnswerQuestionMessage,
    ) -> None:
        """Route a UI ``answer_question`` to the in-flight control-protocol turn.

        The model raised ``AskUserQuestion`` mid-turn; the can_use_tool handler
        is blocked awaiting the human's answer on the runner's question router.
        Resolving it unblocks the tool call and the turn streams on. Best-effort:
        a late / duplicate / unknown id is a silent no-op in the router, and a
        runner without a question router (legacy non-interactive chat) is logged,
        never fatal — a chat answer must never crash the connection.
        """
        # No token handling here: persistence mints its own token from the
        # connect-validated identity (_mint_persistence_token), so a parked
        # question outliving the browser token no longer affects the saved turn.
        question_id = msg.get("question_id", "")
        answer = msg.get("answer", "")
        # Route by question_id to the session that OWNS the parked turn — which,
        # after a reload, is the PRE-reload session, not this socket's fresh one.
        # Falls back to this socket's runner for an unknown id (a stale/duplicate
        # answer is a harmless no-op in the router).
        parked = self._parked.pop(question_id, None)
        target = parked.session if parked is not None else session
        if target.runner is None:
            return
        # Persist the answer BEFORE unblocking the model: the turn task is still
        # parked, so there is no concurrent ``turn_seq`` writer (no race), and the
        # poll flips the question to answered the instant the answer lands.
        if parked is not None:
            with contextlib.suppress(Exception):
                await parked.persister.persist_answer(question_id, answer)
        try:
            await target.runner.answer_question(question_id, answer)
        except Exception as exc:  # noqa: BLE001 — best-effort UI envelope
            (target.log or logger).warning(
                "answer_question could not be routed (qid=%s): %s",
                question_id, exc,
            )

    async def _run_claude_and_stream(
        self,
        ws: ServerConnection,
        session: BridgeSession,
        *,
        message: str,
        project_path: str,
        attachment_paths: list[tuple[str, str, str]] | None,
        record: _TurnRecord,
        session_id: str | None,
        model: str,
        replay_mode: bool,
        self_heal: bool = False,
        persister: _IncrementalTurnPersister | None = None,
        conversation_id: str = "",
    ) -> tuple[bool, bool]:
        """Run Claude, stream to the WS, record the turn.

        Two prompt strategies:
          * ``session_id`` set, ``replay_mode=False`` — fast path: ``--resume``
            the claude session and send only the new message.
          * ``session_id=None``, ``replay_mode=True`` — replay: the full
            transcript is in ``message``; no ``--resume``.

        ``self_heal`` (fast path only): a stale ``--resume`` fails before any
        real assistant output with an error. When set, that early error is
        SUPPRESSED (not flashed to the UI) and reported via the second return
        value so the caller can retry with replay.

        Returns ``(produced_real_output, stale_resume)``.
        """
        assert session.runner is not None
        real_output = False
        stale = False
        # Re-mint the per-dialog-user MCP token and rewrite the session's config
        # right before the turn, so a long conversation never hits an expired
        # token mid-flight and every MCP call is attributed to THIS user (scoped
        # by the gateway's RBAC), never the shared admin key. Fall back to the
        # deterministic path on a transient rewrite failure (the prior file's
        # token is still within TTL). A session without a per-user config is a
        # chat with Council MCP switched off (``council_mcp=False``): no config.
        if session.mcp_config_path:
            written = write_user_mcp_config(
                session.auth, self._settings, session.session_id,
            )
            mcp_config_path = written or session.mcp_config_path
        else:
            mcp_config_path = ""
        # The UI socket is a BEST-EFFORT sink, not a dependency of the turn:
        # once it drops we keep running + accumulating so the assistant side is
        # still persisted server-side (the user sees it on reload). Flips False
        # the first time a send fails.
        socket_alive = True
        async for protocol_msg in session.runner.run_turn(
            message=message,
            project_path=project_path,
            session_id=session_id,
            mcp_config_path=mcp_config_path,
            attachment_paths=attachment_paths,
            replay_mode=replay_mode,
            # The model the project chose, read immediately before this turn. No
            # caller of run_turn inherits a configured default: this IS the choice.
            model=model,
            # The AI Chat clone dir is named by project UUID and has no
            # ``.claude/settings.json``, so the runner can't derive the project
            # name from disk (unlike a workspace stand). Pass the resolved session
            # project so the system prompt names it and the assistant calls the AI
            # Council MCP tools with ``project="<name>"`` on the first try.
            project_name=session.project.project_name,
        ):
            mtype = protocol_msg["type"]
            if mtype in ("text_delta", "narration", "tool_start", "tool_result", "turn_complete"):
                real_output = True
            # Register a parked question so a reconnected socket can route its
            # answer here (the turn blocks on the human until answered), and so
            # the close path keeps this session alive instead of resolving empty.
            if mtype == "question_raised" and persister is not None and conversation_id:
                qid = str(protocol_msg.get("question_id", ""))
                if qid:
                    self._prune_parked()
                    self._parked[qid] = _ParkedQuestion(
                        session, conversation_id, persister,
                    )
            # Stale --resume: an error before any real output. Swallow it and
            # signal the caller to fall back to replay instead of flashing it.
            if self_heal and mtype == "error" and not real_output:
                stale = True
                (session.log or logger).warning(
                    "stale --resume detected (error before output); "
                    "falling back to replay",
                )
                break
            if mtype == "error" and not real_output:
                protocol_msg = _explain_dead_signin(session, protocol_msg)
            # A tool_result may carry inline images (e.g. a screenshot). Write
            # them to scratch — the harvester uploads them as inline artifacts at
            # turn end — and strip the heavy bytes so they never hit the WS or the
            # durable jsonb row. No-op for every other message.
            if mtype == "tool_result" and protocol_msg.get("images"):
                protocol_msg = _materialize_tool_result_images(session, protocol_msg)
            # Accumulate ALWAYS — persistence must never depend on the live
            # socket (the workspace lesson: persistence that dies with the socket
            # loses answers).
            _record_event(record, protocol_msg)
            # Stream best-effort: a dead socket used to RAISE here and discard the
            # accumulated answer (lost-message / stuck-409 / reload-loss bugs). Now a
            # failed send only ends the live stream; the turn finishes and persists.
            if socket_alive:
                socket_alive = await stream_frame(
                    ws, protocol_msg, conversation_id, session.log or logger,
                )
            # Persist incrementally AFTER the live send (send-first keeps token
            # latency unchanged). Runs regardless of socket state so the answer
            # is durable as it streams (contract I1).
            if persister is not None:
                await persister.on_event(protocol_msg)
            # Fan out to the conversation's replay buffer + any RESUMED socket
            # (a reconnected tab / a second tab). Runs regardless of the original
            # socket's state, so the buffer keeps filling after the original
            # socket drops and a reconnect can replay + continue the turn.
            if conversation_id:
                await self._turn_hub.publish(conversation_id, protocol_msg)
        return real_output, stale

    async def _replay_turn(
        self,
        ws: ServerConnection,
        session: BridgeSession,
        conversation_id: str,
        content: str,
        attachment_paths: list[tuple[str, str, str]],
        record: _TurnRecord,
        *,
        model: str,
        persister: _IncrementalTurnPersister | None = None,
    ) -> tuple[bool, bool]:
        """Run one turn by replaying the stored transcript (no ``--resume``).

        Loads the prior transcript, appends this turn, and runs claude with the
        whole thing in the prompt. Returns ``(has_output, load_ok)``.
        """
        prior, load_ok = await self._load_transcript(session, conversation_id)
        # The user message was persisted just before this, so a successful load
        # already ends with it — only append when it's missing (persist failed),
        # so replay correctness doesn't depend on persistence yet the current
        # turn isn't double-included.
        already_present = bool(
            prior
            and prior[-1].get("kind") == "user_message"
            and (prior[-1].get("content") or "") == content
        )
        if not already_present:
            prior.append({"kind": "user_message", "content": content})
        has_output, _ = await self._run_claude_and_stream(
            ws, session,
            message=build_replay_prompt(prior),
            project_path=session.project.project_path,
            attachment_paths=attachment_paths or None,
            record=record,
            session_id=None,
            model=model,
            replay_mode=True,
            self_heal=False,
            persister=persister,
            conversation_id=conversation_id,
        )
        return has_output, load_ok

    # --- Conversation persistence helpers (migration 025) ---

    async def _harvest_and_upload_artifacts(
        self, session: BridgeSession, conversation_id: str,
    ) -> list[dict[str, Any]]:
        """Upload files the agent wrote to scratch; return attachment refs.

        Scans the session's scratch dir for new/changed files and uploads each
        as a conversation artifact AS THE USER (fresh minted token, like the
        persistence path). Returns one ``{kind:"artifact", ...}`` descriptor per
        successfully stored file for the assistant message's ``attachments``.
        Best-effort: a failed upload is logged and skipped, never raised.
        """
        harvester = session.harvester
        if harvester is None:
            return []
        files = harvester.harvest()
        if not files:
            return []
        log = session.log or logger
        token = self._token_as(session.auth)
        refs: list[dict[str, Any]] = []
        for f in files:
            try:
                artifact_id = await self._conversations.upload_artifact(
                    conversation_id, token,
                    filename=f.filename, mime_type=f.mime_type, content=f.content,
                )
            except Exception as exc:  # noqa: BLE001 — upload is best-effort
                log.warning("artifact upload failed (%s): %s", f.filename, exc)
                continue
            if not artifact_id:
                continue
            refs.append({
                "kind": "artifact",
                "artifact_id": artifact_id,
                "filename": f.filename,
                "mime_type": f.mime_type,
                "size": len(f.content),
                "sha256": f.sha256,
            })
        if refs:
            log.info("Harvested %d artifact(s) for conversation %s",
                     len(refs), conversation_id)
        return refs

    def _mint_persistence_token(self, user_id: str, *, company_id: str, role: str) -> str:
        """Mint a fresh session token for a connect-validated user identity.

        The bridge persists conversation rows to api-gateway AS THE USER, but
        the browser's access token is short-lived (10 min) and managed by a
        client that can be asleep, a throttled background tab, or clock-skewed —
        so borrowing it for server-side writes is inherently fragile (it 401s).
        Instead we mint our own token for the identity validated at WS-connect
        (:func:`validate_jwt`), signed with the SAME ``jwt_secret`` api-gateway
        verifies with. Re-minted per delivery attempt, so persistence never
        depends on a browser token's freshness — the "rock-solid tokens" fix.

        The identity is the WHOLE identity: user, active company and platform
        role (:class:`AuthInfo` says the same). ``/conversations/*`` answers to
        ``chat:view`` / ``chat:edit`` read in the caller's company (ADR-120), so a
        token minted from ``sub`` alone reads as a member of no company and every
        one of those gates refuses it. That is why ``company_id`` and ``role``
        have no defaults: forgetting them is a silent 404 on every write.
        """
        return mint_session_token(
            user_id,
            self._settings.jwt_secret,
            ttl_seconds=self._settings.persistence_token_ttl_seconds,
            role=role,
            company_id=company_id,
        )

    def _token_as(self, auth: AuthInfo) -> str:
        """A persistence token for a live session's own identity."""
        return self._mint_persistence_token(
            auth.user_id, company_id=auth.company_id, role=auth.role,
        )

    def _chat_model_offer(self) -> ChatModelOffer:
        """The models this host's CLI names, or the built-in list saying why."""
        return ChatModelOffer.from_host(read_host_claude_settings())

    async def _resolve_chat_model(self, project_id: str, user_token: str) -> str:
        """The model this project's chat runs, or `_ChatModelUnavailableError` naming the cause.

        Read before the session opens and before EVERY turn, so a choice saved a second
        ago applies immediately and a grant/choice withdrawn mid-session stops the next
        turn. A stored value the installation no longer offers is refused, never
        silently replaced (the reviewer setting's rule, ADR-165).
        """
        try:
            offer = self._chat_model_offer()
        except ChatModelsSettingError as exc:
            raise _ChatModelUnavailableError(
                f"this host's model list cannot be read: {exc}",
                "chat_settings_unreadable",
            ) from exc
        try:
            blob = await self._chat_settings.read(project_id, user_token)
        except ChatSettingsUnreadableError as exc:
            raise _ChatModelUnavailableError(str(exc), "chat_settings_unreadable") from exc
        try:
            return read_chat_settings(blob, offer).model
        except UnusableChatModelError as exc:
            raise _ChatModelUnavailableError(str(exc), "chat_model_unusable") from exc

    async def _verify_persistence_auth(self) -> None:
        """Fail-closed startup probe: confirm api-gateway accepts a token we mint.

        A ``jwt_secret`` mismatch between the bridge and api-gateway would make
        EVERY persistence call 401 — silently breaking chat history (exactly the
        class of bug this work eliminates). We catch that config error at boot:
        mint a probe token and call ``/auth/whoami`` (validated by AuthMiddleware,
        no DB round-trip).

        * 200 → secret matches; proceed.
        * 401 → DEFINITIVE secret mismatch → raise, refusing to start (loud).
        * unreachable / 5xx / 503 → cannot determine (gateway still starting);
          proceed with a warning. The outbox buffers, and a real secret mismatch
          would then surface as repeated delivery 401s (alertable), never silent.
        """
        token = self._mint_persistence_token("readiness-probe", company_id="", role="user")
        url = f"{self._settings.api_gateway_url}/api/v1/auth/whoami"
        attempts = max(1, self._settings.readiness_probe_attempts)
        async with httpx.AsyncClient(timeout=5.0) as client:
            for i in range(attempts):
                try:
                    resp = await client.get(
                        url, headers={"Authorization": f"Bearer {token}"},
                    )
                except Exception as exc:  # noqa: BLE001 — any transport error is transient
                    logger.warning(
                        "persistence auth probe unreachable (attempt %d/%d): %s",
                        i + 1, attempts, exc,
                    )
                else:
                    if resp.status_code == 200:
                        logger.info(
                            "persistence auth verified — api-gateway accepts "
                            "bridge-minted tokens",
                        )
                        return
                    if resp.status_code == 401:
                        msg = (
                            "FATAL: api-gateway rejected a bridge-minted token "
                            "(401). AI_COUNCIL_BRIDGE_JWT_SECRET does not match "
                            "api-gateway's AI_COUNCIL_JWT_SECRET — chat history "
                            "would be silently lost. Refusing to start; fix the "
                            "secret and restart."
                        )
                        logger.critical(msg)
                        raise RuntimeError(msg)
                    logger.warning(
                        "persistence auth probe got HTTP %d (attempt %d/%d)",
                        resp.status_code, i + 1, attempts,
                    )
                if i < attempts - 1:
                    await asyncio.sleep(self._settings.readiness_probe_backoff_seconds)
        logger.warning(
            "persistence auth UNVERIFIED after %d attempt(s) — api-gateway "
            "unreachable. Proceeding: the outbox buffers durably and delivery-time "
            "auth failures are surfaced; verify AI_COUNCIL_BRIDGE_JWT_SECRET if "
            "history never persists.",
            attempts,
        )

    async def _deliver_outbox_record(self, rec: OutboxRecord) -> None:
        """Deliver one queued row to api-gateway (the OutboxWriter's sink).

        Maps the HTTP outcome to the writer's retry contract:

        * 400/403/404/422 — terminal: the conversation is gone, the row is
          malformed, or its writer no longer holds ``chat:edit`` (ADR-120);
          retrying never helps — and the queue is a strict FIFO, so a row
          retried forever would wedge every conversation behind it — so drop
          it (loudly).
        * 500 — a definitive server error from a REACHABLE gateway. Usually a
          transient state-service blip (retried), but a poison row the DB can
          never store would loop forever; signalled as
          ``ProcessingPersistError`` so the writer quarantines it after N tries
          instead of wedging the whole FIFO.
        * everything else (401 auth blip, 408/429, 502/503/504, network) — a
          plain transient outage: retried until it lands.
        """
        # As the writer the row was queued for — the session that wrote it may be gone.
        token = self._mint_persistence_token(
            rec.user_id, company_id=rec.company_id, role=rec.writer_role,
        )
        try:
            await self._conversations.append_message(
                rec.conversation_id, token,
                role=rec.role, kind=rec.kind, content=rec.content,
                payload=rec.payload, attachments=rec.attachments,
                prompt_request_id=rec.prompt_request_id, turn_seq=rec.turn_seq,
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (400, 403, 404, 422):
                raise TerminalPersistError(
                    f"gateway {status}: {exc.response.text[:200]}",
                ) from exc
            if status == 500:
                raise ProcessingPersistError(
                    f"gateway 500: {exc.response.text[:200]}",
                ) from exc
            raise TransientPersistError(f"gateway {status}") from exc
        except Exception as exc:
            raise TransientPersistError(str(exc)) from exc

    def _on_outbox_drop(self, rec: OutboxRecord, reason: str) -> None:
        """Loud sink for a row that can never be delivered (never silent).

        This is the only path by which a row leaves the queue without being
        persisted; surfacing it is the contract. A metric/alert is wired here in
        the observability step.
        """
        logger.error(
            "conversation row permanently undelivered (conv=%s kind=%s turn_seq=%d): %s",
            rec.conversation_id, rec.kind, rec.turn_seq, reason,
        )

    def _on_outbox_quarantine(self, rec: OutboxRecord, reason: str) -> None:
        """Sink for a poison row moved to the dead-letter table.

        Unlike a terminal drop, the data is NOT discarded — it is preserved in
        ``dead_rows`` for inspection / manual replay. The OutboxWriter already
        logs the quarantine loudly; this hook is the wiring point for a
        metric/alert in the observability step.
        """

    async def _load_transcript(
        self, session: BridgeSession, conversation_id: str,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Load the prior transcript.

        Returns ``(messages, ok)``: ``ok=False`` distinguishes a genuine load
        FAILURE (e.g. 401) from a legitimately empty transcript (turn 1) so the
        caller can warn instead of silently replaying an empty context.
        """
        token = self._token_as(session.auth)
        try:
            return await self._conversations.list_messages(conversation_id, token), True
        except Exception as exc:
            (session.log or logger).warning(
                "Failed to load transcript for %s: %s", conversation_id, exc,
            )
            return [], False

    async def _handle_cancel(
        self, ws: ServerConnection, sockets: SocketSessions, msg: CancelMessage,
    ) -> None:
        """Stop the running turn the client named and tell it what that ACHIEVED.

        The turn is the one of ``conversation_id`` — a socket carries the turns of
        several conversations; without the id, the one turn this socket runs. Every
        branch answers: a cancel whose verdict never reaches the caller is the
        defect this method exists to close — the client cannot tell "stopped" from
        "we asked and nobody was listening", renders the optimistic one, and the
        person is told the turn ended while it runs on. What the stopped turn never
        read runs next (``ChatInbox.after_turn``): the person asked to stop this answer, not
        to take back what they said after it.
        """
        conversation_id = msg.get("conversation_id", "")
        live = [t for s in sockets if (t := self._turns.live_turn(s)) is not None]
        turn = (
            self._turns.live_for_conversation(conversation_id) if conversation_id
            else live[0] if len(live) == 1 else None
        )
        # A conversation id is all the frame names; a turn that is not the sender's is not theirs to stop.
        if turn is None or turn.session.runner is None or turn.session.auth.user_id != sockets.primary.auth.user_id:
            outcome = CancelOutcome.NOTHING_TO_STOP
            await send_cancel_ack(ws, outcome, _CANCEL_ACK_MESSAGES[outcome], conversation_id)
            return
        self._abandon_parked(turn.session)
        turn.session.runner.resolve_pending_questions("")
        outcome = await turn.session.runner.cancel(
            confirm_within=self._settings.cancel_confirm_seconds,
            escalate=True,
        )
        await send_cancel_ack(ws, outcome, _CANCEL_ACK_MESSAGES[outcome], turn.conversation_id)

    async def serve(self) -> None:
        """Start the WebSocket server."""
        _log_startup(self._settings, self._chat_model_offer)

        # Fail-closed: refuse to start if the gateway would reject our tokens
        # (a jwt_secret mismatch that would silently lose all chat history).
        await self._verify_persistence_auth()

        await self._session_manager.start_periodic_cleanup()
        # Start the durable-persistence writer. It immediately drains any backlog
        # left by a previous run (crash recovery) and then delivers live rows.
        self._outbox_writer_task = asyncio.create_task(self._outbox_writer.run())
        backlog = await self._outbox.count()
        if backlog:
            logger.info("Outbox recovery: %d undelivered row(s) queued from a prior run", backlog)

        try:
            async with websockets.serve(
                self.handler,
                self._settings.host, self._settings.port,
                max_size=75 * 1024 * 1024,  # 75MB — base64 inflates ~33%, supports 50MB total attachments
                # Plain HTTP on this port is the chat's settings read and the metrics
                # scrape (chat_settings_http); a WebSocket upgrade passes untouched.
                process_request=self._chat_settings_http,
                logger=server_logger(),
            ):
                logger.info("Claude bridge listening on ws://%s:%d", self._settings.host, self._settings.port)
                await asyncio.Future()  # Run forever
        finally:
            # A turn still running when the bridge goes away must record how it
            # ended while the outbox is still open and the sessions alive.
            await self._turns.stop_all(BRIDGE_SHUTTING_DOWN)
            await self._session_manager.shutdown()
            await self._outbox_writer.stop()
            if self._outbox_writer_task is not None:
                self._outbox_writer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._outbox_writer_task
            await self._outbox.close()
            await self._conversations.aclose()
            await self._resolver.aclose()
            await self._permissions.aclose()
            await self._friends.aclose()
            await self._chat_settings.aclose()


def _configure_structlog() -> None:
    """structlog renders event + key=value; stdlib adds timestamp, level and logger name.

    The bridge logs in both styles — keywords, and stdlib positional arguments
    (``logger.error("... conversation=%s ...", cid)``) — so the chain interpolates the latter
    first. Without that step a message printed its raw format string and a ``positional_args``
    tuple, the dropped-row ERROR included.
    """
    structlog.configure(
        processors=[
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.dev.ConsoleRenderer(colors=False, pad_event_to=30),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


def main() -> None:
    """Entry point for `python -m claude_bridge.main`."""
    settings = BridgeSettings()
    log_file = settings.log_file

    # The bridge owns this directory (see ``_bridge_state_root``); create it
    # before the handler opens the file, or a first run dies on a missing
    # parent instead of logging. 0700 because the log carries whole prompts.
    Path(log_file).parent.mkdir(parents=True, mode=0o700, exist_ok=True)

    # File handler for persistent logs
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(logging.DEBUG)

    # Timestamp format for stdlib loggers (httpx, websockets, etc.)
    log_format = "%(asctime)s %(levelname)s [%(name)s] %(message)s"

    # Console + file
    logging.basicConfig(
        level=logging.INFO,
        format=log_format,
        datefmt="%Y-%m-%dT%H:%M:%S",
        handlers=[logging.StreamHandler(), file_handler],
    )

    _configure_structlog()

    structlog.get_logger().info("Log file", path=log_file)

    asyncio.run(run_until_sigterm(BridgeServer(settings).serve()))


if __name__ == "__main__":
    main()
