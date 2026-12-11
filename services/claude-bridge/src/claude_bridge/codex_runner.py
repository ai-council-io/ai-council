"""Codex CLI subprocess management and JSONL stream parsing.

Implements the second concrete :class:`Runner` (T7.1) per ADR-026
(Multi-backend vendor runners). Spawns ``codex exec --json`` and
translates its newline-delimited JSON event stream into the bridge's
``ServerMessage`` union.

This module currently covers T7.3.a (skeleton + ``build_codex_command``)
and T7.3.b (``parse_codex_stream_line``). The subprocess plumbing
(``run_turn``) and the permission flow (``answer_permission``) ship
in T7.3.c–T7.3.d — see ``knowledge/note/5754a4a15357402e9485bba534172233`` for the open
items.

**Approval-flow divergence from ADR-026 §3** (T7.3 finding, fixed in
the design here): the OpenAI Codex CLI does NOT surface approval
prompts through the ``--json`` JSONL stream — ``--ask-for-approval``
prompts are interactive-only. The bridge therefore runs Codex with
``--ask-for-approval never``; the sandbox setting is the safety net.
``CodexRunner.answer_permission`` raises NotImplementedError with a
clear message until an alternate surface (Codex SDK MCP-mode, future
hook API) lets us reinstate the protocol-level flow. Tracked in the
knowledge entry ``codex-exec-json-no-approval-channel``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from structlog.stdlib import BoundLogger


from claude_bridge.config import BridgeSettings
from claude_bridge.protocol import (
    ErrorResponse,
    ServerMessage,
    SessionStartedResponse,
    TextDeltaResponse,
    ThinkingDeltaResponse,
    ToolResultResponse,
    ToolStartResponse,
    TurnCompleteResponse,
)
from claude_bridge.runner_protocol import CancelOutcome, terminate_process
from claude_bridge.token_extractors import extract_codex_usage

# A cancel escalation signals the process, so it must reap the SUBTREE: these
# CLIs spawn tool children, and killing only the pid re-parents them onto
# whatever PID 1 happens to be.
_CANCEL_SIGTERM_GRACE_SECONDS = 5.0


logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Command builder
# ---------------------------------------------------------------------------


def build_codex_command(
    *,
    settings: BridgeSettings,
    message: str,
    session_id: str | None,
    mcp_config_path: str,
    attachment_paths: list[tuple[str, str, str]] | None = None,
    dev_mode: bool = False,
    model: str = "",
) -> list[str]:
    """Build the ``codex exec`` argv for one turn.

    Args:
        settings: Bridge settings supplying binary path + default model
            + default sandbox.
        message: User-visible prompt text. Attachment XML tags are
            appended in the same format as ``build_claude_command``.
        session_id: Codex thread id to resume; ``None`` for a fresh
            thread.
        mcp_config_path: Path to the bridge's MCP config file. Codex
            reads MCP config from ``~/.codex/config.toml`` (no CLI flag),
            so this argument is currently informational — the actual
            wiring is the council-agent's job at task-spawn time
            (T7.3.e). Accepting it here keeps the :class:`Runner`
            protocol contract consistent across vendors.
        attachment_paths: Same shape as the Claude builder — inlined as
            ``<attached_image>`` / ``<attached_file>`` XML tags.
        dev_mode: When ``True``, the workspace-task posture: forces
            ``--sandbox workspace-write`` regardless of
            ``settings.codex_sandbox`` so the runner can edit files in
            the task directory. Approval policy is always ``never``
            (see module docstring).

    Returns:
        Argv list ready for ``asyncio.create_subprocess_exec``.
    """
    # mcp_config_path is part of the Runner protocol but Codex consumes
    # MCP config via ~/.codex/config.toml, not a CLI flag. We log so a
    # missing config is loud during early integration; the file writer
    # (T7.3.e) will replace this with active use.
    if mcp_config_path:
        logger.debug(
            "Codex MCP config path supplied — wiring is the agent-side "
            "TOML writer's job (T7.3.e)",
            mcp_config_path=mcp_config_path,
        )

    effective_message = message
    if attachment_paths:
        tags: list[str] = []
        for file_path, mime_type, name in attachment_paths:
            if mime_type.startswith("image/"):
                tags.append(f'<attached_image path="{file_path}" />')
            else:
                tags.append(f'<attached_file path="{file_path}" name="{name}" />')
        effective_message = message + "\n\n" + "\n".join(tags)

    # dev_mode wins over settings.codex_sandbox so the workspace-task
    # path is invariant regardless of how the read-only chat sandbox
    # was tuned in env. Same shape as T7.2.b for Claude permission_mode.
    sandbox = "workspace-write" if dev_mode else settings.codex_sandbox

    cmd: list[str] = [settings.codex_binary, "exec"]

    # Resume goes immediately after `exec`: `codex exec resume <id> ...`.
    if session_id:
        cmd.extend(["resume", session_id])

    cmd.extend([
        "--json",
        "--model",
        model or settings.codex_model,
        "--sandbox",
        sandbox,
        "--ask-for-approval",
        "never",
    ])

    # Prompt is always the trailing positional. Codex `exec` reads it
    # as a single argument (no `-p` flag like Claude).
    cmd.append(effective_message)

    return cmd


# ---------------------------------------------------------------------------
# Stream parser
# ---------------------------------------------------------------------------


# Item types we recognise but intentionally drop from the chat stream.
# - file_change: surfaced via diff panel reading working-tree state (T6.5)
# - web_search:  rendered as a tool pill via item.started/completed; we
#                only fold the `web_search` *completed* item into a tool
#                pill if Codex emits it that way. For now skip — too
#                noisy without a UI affordance.
# - todo_list:   plan-update events; Codex CLI's interactive UX, not
#                the bridge's chat surface.
_KNOWN_ITEM_SKIP: frozenset[str] = frozenset({
    "file_change",
    "web_search",
    "todo_list",
})


def parse_codex_stream_line(line: str, model: str = "") -> list[ServerMessage] | None:
    """Parse one JSONL line from ``codex exec --json``.

    Returns:
        - ``[]`` when the line is recognised but intentionally produces
          no protocol messages (turn.started, item.updated,
          item.completed for known-but-unmapped types like file_change).
        - ``list[ServerMessage]`` (length ≥ 1) when the line maps to one
          or more bridge events.
        - ``None`` when the line is malformed JSON, has an unknown
          top-level ``type``, or references an unknown ``item.type``.
          The caller logs it for diagnostics — same contract as
          :func:`claude_bridge.claude_code_runner.parse_stream_line`.
    """
    line = line.strip()
    if not line:
        return []

    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None

    msg_type = data.get("type")

    if msg_type == "thread.started":
        return _handle_thread_started(data)
    if msg_type == "turn.started":
        return []
    if msg_type == "turn.completed":
        return _handle_turn_completed(data, model)
    if msg_type == "turn.failed":
        return _handle_turn_failed(data)
    if msg_type == "item.started":
        return _handle_item_started(data)
    if msg_type == "item.updated":
        # Mid-execution progress; nothing to surface to the chat stream.
        return []
    if msg_type == "item.completed":
        return _handle_item_completed(data)
    if msg_type == "error":
        return _handle_error(data)

    return None


def _handle_thread_started(data: dict[str, Any]) -> list[ServerMessage]:
    return [
        SessionStartedResponse(
            type="session_started",
            session_id=str(data.get("thread_id", "")),
            # Codex doesn't include model in thread.started yet — see
            # github.com/openai/codex/issues/14736; UI keeps the model
            # label from the task config in this case.
            model=str(data.get("model", "")),
        )
    ]


def _handle_turn_completed(data: dict[str, Any], model: str) -> list[ServerMessage]:
    # Codex reports tokens only; ``model`` is the one the runner asked for — the stream does not say
    # which answered (github.com/openai/codex/issues/14736).
    return [TurnCompleteResponse(
        type="turn_complete",
        session_id="",
        duration_ms=0,
        usage=extract_codex_usage(data, model=str(data.get("model") or model)),
    )]


def _handle_turn_failed(data: dict[str, Any]) -> list[ServerMessage]:
    err = data.get("error") or {}
    if isinstance(err, dict):
        message = str(err.get("message", "Codex turn failed"))
    else:
        message = str(err) if err else "Codex turn failed"
    return [
        ErrorResponse(
            type="error",
            message=message,
            code="codex_turn_failed",
        )
    ]


def _handle_error(data: dict[str, Any]) -> list[ServerMessage]:
    return [
        ErrorResponse(
            type="error",
            message=str(data.get("message", "Codex error")),
            code="codex_error",
        )
    ]


def _handle_item_started(data: dict[str, Any]) -> list[ServerMessage] | None:
    item = data.get("item")
    if not isinstance(item, dict):
        return None
    item_type = item.get("type")

    if item_type == "command_execution":
        return [
            ToolStartResponse(
                type="tool_start",
                tool_use_id=str(item.get("id", "")),
                tool="command_execution",
                input={"command": str(item.get("command", ""))},
            )
        ]

    if item_type == "mcp_tool_call":
        # Namespace as <server>::<tool> so the UI can reuse the existing
        # mcp__... rendering it does for Claude tool_use blocks.
        server = str(item.get("server", ""))
        tool = str(item.get("tool", ""))
        full_name = f"{server}::{tool}" if server else tool
        args = item.get("arguments") or {}
        return [
            ToolStartResponse(
                type="tool_start",
                tool_use_id=str(item.get("id", "")),
                tool=full_name,
                input=args if isinstance(args, dict) else {},
            )
        ]

    if item_type in _KNOWN_ITEM_SKIP:
        return []

    if item_type in {"agent_message", "reasoning"}:
        # These are completed-only — start has no payload worth surfacing.
        return []

    return None


def _handle_item_completed(data: dict[str, Any]) -> list[ServerMessage] | None:
    item = data.get("item")
    if not isinstance(item, dict):
        return None
    item_type = item.get("type")

    if item_type == "agent_message":
        return [
            TextDeltaResponse(
                type="text_delta",
                text=str(item.get("text", "")),
            )
        ]

    if item_type == "reasoning":
        return [
            ThinkingDeltaResponse(
                type="thinking_delta",
                text=str(item.get("summary", "")),
            )
        ]

    if item_type == "command_execution":
        is_error = item.get("status") == "failed" or bool(item.get("exit_code", 0))
        return [
            ToolResultResponse(
                type="tool_result",
                tool_use_id=str(item.get("id", "")),
                content=str(item.get("aggregated_output", "")),
                is_error=bool(is_error),
            )
        ]

    if item_type == "mcp_tool_call":
        is_error = item.get("status") == "failed"
        return [
            ToolResultResponse(
                type="tool_result",
                tool_use_id=str(item.get("id", "")),
                content=str(item.get("result", "")),
                is_error=bool(is_error),
            )
        ]

    if item_type in _KNOWN_ITEM_SKIP:
        return []

    return None


# ---------------------------------------------------------------------------
# Runner class
# ---------------------------------------------------------------------------


class CodexRunner:
    """Manages a Codex CLI subprocess for one conversation turn.

    Conforms to the :class:`Runner` protocol (T7.1, ADR-026).

    Two operational modes (mirroring T7.2.b for Claude):

    - ``dev_mode=False`` (default) — read-only chat. Sandbox is whatever
      ``settings.codex_sandbox`` says (default ``read-only``).
    - ``dev_mode=True`` — workspace task. ``--sandbox workspace-write``
      forced regardless of settings.

    ``--ask-for-approval never`` is always set: ``codex exec --json``
    has no approval channel through the JSONL stream (see module
    docstring). The sandbox is the only safety net.

    T7.3.c will replace the :meth:`run_turn` stub with real subprocess
    plumbing. T7.3.d revisits :meth:`answer_permission` if/when an
    alternate Codex approval surface (e.g. Codex SDK MCP-mode) becomes
    practical.
    """

    def __init__(
        self,
        settings: BridgeSettings,
        log: BoundLogger | None = None,
        *,
        dev_mode: bool = False,
    ) -> None:
        self._settings = settings
        self._log = log or logger
        self._process: asyncio.subprocess.Process | None = None
        self._last_stderr: str = ""
        self._dev_mode = dev_mode

    @property
    def dev_mode(self) -> bool:
        """``True`` for workspace task runners."""
        return self._dev_mode

    @property
    def last_stderr(self) -> str:
        """Stderr captured by the most recent :meth:`run_turn`."""
        return self._last_stderr

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def run_turn(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None = None,
        system_prompt_override: str = "",  # noqa: ARG002 — mentor flow is claude-only for now
        permission_mode_override: str = "",  # noqa: ARG002 — plan-mode is claude-only
        project_name: str = "",  # noqa: ARG002 — project-hint prompt is claude-only
        model: str | None = None,
    ) -> AsyncIterator[ServerMessage]:
        """Spawn ``codex exec --json`` and yield parsed protocol messages.

        Mirrors :meth:`ClaudeCodeRunner.run_turn`: spawn the vendor CLI
        with PIPE stdout/stderr and DEVNULL stdin, async-iterate over
        stdout lines, hand each line to :func:`parse_codex_stream_line`,
        relay parsed messages to the caller, log unparsed lines for
        diagnostics. On exit (normal or via ``CancelledError``) the
        subprocess is awaited with a 2 s grace before SIGKILL, and any
        stderr is captured into ``self._last_stderr``.

        T7.3.c implementation (ADR-026).
        """
        self._last_stderr = ""

        cmd = build_codex_command(
            model=model or "",
            settings=self._settings,
            message=message,
            session_id=session_id,
            mcp_config_path=mcp_config_path,
            attachment_paths=attachment_paths,
            dev_mode=self._dev_mode,
        )

        self._log.info("Starting codex subprocess", cwd=project_path, session=session_id)
        self._log.info("Codex command", cmd=" ".join(cmd))

        self._process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            cwd=project_path,
            # 10 MB per line — Codex's `aggregated_output` for command
            # executions can be large; same ceiling as Claude's
            # stream-json lines.
            limit=10 * 1024 * 1024,
        )

        # Counters live outside the try so the `finally` block can log
        # them even if the body raises before the loop body executes
        # (e.g. assert failure on missing stdout). Mirrors the same
        # pattern Claude's runner has but with the binding hoisted to
        # silence pyright's "possibly unbound" narrowing.
        lines_read = 0
        lines_yielded = 0
        try:
            assert self._process.stdout is not None
            async for raw_line in self._process.stdout:
                line = raw_line.decode("utf-8", errors="replace")
                lines_read += 1
                msgs = parse_codex_stream_line(line, model or "")
                if msgs is None:
                    if line.strip():
                        self._log.warning(
                            "Unparsed codex stdout",
                            line_num=lines_read,
                            content=line.strip()[:300],
                        )
                    continue
                for msg in msgs:
                    lines_yielded += 1
                    self._log.debug("Relay", msg_type=msg.get("type", "unknown"))
                    yield msg
        except asyncio.CancelledError:
            await self.cancel()
            raise
        finally:
            if self._process.returncode is None:
                try:
                    await asyncio.wait_for(self._process.wait(), timeout=2.0)
                except TimeoutError:
                    self._process.kill()
                    await self._process.wait()
            if self._process.stderr:
                stderr_data = await self._process.stderr.read()
                if stderr_data:
                    self._last_stderr = stderr_data.decode("utf-8", errors="replace")
                    self._log.warning("Codex stderr", stderr=self._last_stderr[:2000])
            rc = self._process.returncode
            self._log.info(
                "Codex subprocess exited",
                returncode=rc,
                stdout_lines=lines_read,
                yielded=lines_yielded,
            )
            self._process = None

    async def interject(self, content: str, message_id: str = "") -> bool:
        """Never — this runner has no live turn to speak into.

        Codex is spawned fresh per turn with ``stdin=DEVNULL``, so there is no
        channel to hand the human's words to while it works. Stated here rather
        than inherited from the protocol default so the limitation is visible at
        the implementation that has it: a workspace on this backend gets the
        human's correction at the next turn, not inside the current one.
        """
        return False

    async def cancel(
        self,
        *,
        confirm_within: float | None = None,  # noqa: ARG002 - no interrupt channel to wait on
        escalate: bool = False,  # noqa: ARG002 - signalling IS the only mechanism here
    ) -> CancelOutcome:
        """Terminate the active subprocess if running, and report the outcome.

        Idempotent: no-op when no process is active. Mirrors
        :meth:`ClaudeCodeRunner.cancel` — SIGTERM with a short grace window
        before SIGKILL, reaping the subtree rather than the pid alone.

        ``confirm_within`` / ``escalate`` are accepted and ignored: those exist
        for the control protocol, where a cancel is a REQUEST the CLI may not
        read. Codex is stopped by signalling the process, so the verdict comes
        from the exit status directly and there is nothing to wait on or
        escalate to. Implementation arrives with T7.3.c when :meth:`run_turn`
        actually spawns a process; until then this is always a no-op.
        """
        if self._process is None:
            return CancelOutcome.NOTHING_TO_STOP
        if self._process.returncode is not None:
            return CancelOutcome.NOTHING_TO_STOP

        self._log.info("Cancelling codex subprocess")
        if await terminate_process(self._process, grace=_CANCEL_SIGTERM_GRACE_SECONDS):
            return CancelOutcome.STOPPED
        self._log.warning("Cancel could not confirm the codex subprocess exited")
        return CancelOutcome.UNCONFIRMED

    async def answer_permission(self, request_id: str, decision: str) -> None:
        """Resolve a pending permission_request from the assistant.

        **Not implemented for Codex.** The OpenAI Codex CLI's
        ``exec --json`` mode does NOT surface approval prompts through
        the JSONL stream (per
        https://developers.openai.com/codex/cli/reference) — this is
        an upstream constraint, not a bridge gap. The runner therefore
        always launches Codex with ``--ask-for-approval never``, and the
        sandbox setting (``read-only`` for chat, ``workspace-write``
        for workspace tasks) is the safety net.

        Diverges from ADR-026 §3 (which assumed adapter-side prompt
        proxying); the divergence is documented in the knowledge entry
        ``codex-exec-json-no-approval-channel``.

        T7.3.d will revisit this if/when an alternative Codex approval
        surface becomes practical (Codex SDK MCP-mode, hooks API).

        Raises:
            NotImplementedError: always — Codex has no approval channel
                in the bridge's current execution mode.
        """
        msg = (
            "CodexRunner.answer_permission is not implementable for "
            "`codex exec --json`: the JSONL stream does not carry "
            "approval prompts (per OpenAI Codex CLI reference). Codex "
            "is launched with `--ask-for-approval never`; sandbox is "
            "the safety net. See knowledge note "
            "`codex-exec-json-no-approval-channel` for context. "
            f"(request_id={request_id!r}, decision={decision!r})"
        )
        raise NotImplementedError(msg)

    async def answer_question(self, question_id: str, answer: str) -> bool:
        """Resolve a pending question_raised from the assistant.

        **Not implemented for Codex.** Same upstream constraint as
        :meth:`answer_permission`: ``codex exec --json`` does not pause
        for user clarification mid-turn through the JSONL stream. If
        the question_raised flow ever lands for Codex, it'll go through
        a separate channel (probably the Codex SDK MCP-mode integration).

        Raises:
            NotImplementedError: always — see :meth:`answer_permission`.
        """
        msg = (
            "CodexRunner.answer_question is not implementable for "
            "`codex exec --json`: the JSONL stream does not surface "
            "user-clarification prompts. The question_raised flow has "
            "no Codex CLI surface in non-interactive mode. See "
            "knowledge note `codex-exec-json-no-approval-channel`. "
            f"(question_id={question_id!r}, answer_len={len(answer)})"
        )
        raise NotImplementedError(msg)

    async def close(self) -> None:  # noqa: PLR6301 — protocol no-op
        """No persistent resources — Codex spawns ``codex exec`` per turn."""
        return
