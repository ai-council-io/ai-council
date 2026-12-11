"""Gemini CLI subprocess management and end-of-run JSON parsing.

Third concrete :class:`Runner` (T7.1) per ADR-026 (Multi-backend vendor
runners). Spawns ``gemini -p "..." --output-format json``, awaits full
subprocess completion, parses the single trailing JSON object, and
emits a synthesised event sequence to the bridge's protocol.

This module covers T7.4.a (skeleton + ``build_gemini_command``) and
T7.4.b (``parse_gemini_output``). The subprocess plumbing
(``run_turn``) and the formal permission divergence note land in
T7.4.c–T7.4.d.

**Key shape difference from Claude / Codex runners**: Gemini CLI's
``--output-format json`` emits ONE end-of-run JSON object, not a
per-event stream. The runner therefore:

1. Awaits full subprocess completion.
2. Reads stdout in one go.
3. Parses the trailing JSON object.
4. Emits ``[session_started, text_delta(response), turn_complete]`` —
   or ``[session_started, error]`` when ``error`` is set.

This loses per-token streaming UX (the user sees the response appear
all at once) but matches what Gemini's headless mode actually
produces. Roadmap §7.4 explicitly targets this format.

**Approval-flow divergence from ADR-026 §3** (T7.4 finding, mirrors
T7.3): ``gemini -p ... --output-format json`` does NOT surface
approval prompts through the JSON output. Workspace tasks run with
``--yolo``; read-only chat runs with ``--approval-mode default``
(interactive — but stdin=DEVNULL, so any prompt would just hang the
turn until timeout, which is fine for the read-only posture).
``GeminiCLIRunner.answer_permission`` raises NotImplementedError —
same loud-failure principle as the Codex runner.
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
    TurnCompleteResponse,
)
from claude_bridge.runner_protocol import CancelOutcome, terminate_process
from claude_bridge.token_extractors import extract_gemini_usage

# A cancel escalation signals the process, so it must reap the SUBTREE: these
# CLIs spawn tool children, and killing only the pid re-parents them onto
# whatever PID 1 happens to be.
_CANCEL_SIGTERM_GRACE_SECONDS = 5.0


logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Command builder
# ---------------------------------------------------------------------------


def build_gemini_command(
    *,
    settings: BridgeSettings,
    message: str,
    session_id: str | None,
    mcp_config_path: str,
    attachment_paths: list[tuple[str, str, str]] | None = None,
    dev_mode: bool = False,
    model: str = "",
) -> list[str]:
    """Build the ``gemini`` argv for one headless turn.

    Args:
        settings: Bridge settings supplying binary path + default model
            + default approval mode.
        message: User-visible prompt text. Attachment XML tags are
            appended in the same format as the Claude / Codex builders.
        session_id: Per the :class:`Runner` protocol contract, but
            **gemini-cli does not document a headless session-resume
            flag**. Logged for traceability and otherwise ignored — no
            CLI flag is emitted. If/when gemini ships a resume surface,
            wire it here.
        mcp_config_path: Per the :class:`Runner` protocol contract.
            gemini-cli reads MCP config from ``~/.gemini/settings.json``
            (no CLI flag, like Codex's TOML), so this argument is
            currently informational; the actual wiring is the
            council-agent's settings-writer (T7.4.e).
        attachment_paths: Same XML-tag inlining as the other vendor
            builders.
        dev_mode: When ``True``, the workspace-task posture: forces
            ``--yolo`` (auto-approve every action) and drops
            ``--approval-mode``. When ``False`` (read-only chat), uses
            ``--approval-mode <settings.gemini_approval_mode>`` and no
            yolo — interactive prompts simply hang on stdin=DEVNULL,
            which is the read-only fallback by design.

    Returns:
        Argv list ready for ``asyncio.create_subprocess_exec``.
    """
    if session_id:
        logger.debug(
            "Gemini runner received session_id but headless mode has no "
            "documented resume flag — ignoring",
            session_id=session_id,
        )
    if mcp_config_path:
        logger.debug(
            "Gemini MCP config path supplied — wiring is the agent-side "
            "settings.json writer's job (T7.4.e)",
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

    cmd: list[str] = [
        settings.gemini_binary,
        "--prompt",
        effective_message,
        "--output-format",
        "json",
        "--model",
        settings.gemini_model,
    ]

    if dev_mode:
        # Workspace-task: skip every confirmation, no approval-mode
        # (yolo trumps it; mixing both is noise).
        cmd.append("--yolo")
    else:
        # Read-only chat: keep approval mode interactive. Any actual
        # write/exec confirmation will hang on stdin=DEVNULL — safe by
        # construction (read-only by design).
        cmd.extend(["--approval-mode", settings.gemini_approval_mode])

    return cmd


# ---------------------------------------------------------------------------
# Output parser
# ---------------------------------------------------------------------------


def parse_gemini_output(text: str) -> list[ServerMessage]:
    """Parse the full stdout of ``gemini --output-format json`` to events.

    Synthesises the bridge's three-event sequence
    ``[session_started, text_delta(response), turn_complete]`` for a
    successful turn, or ``[session_started, error]`` when the JSON's
    ``error`` field is set / output is malformed.

    Args:
        text: Full subprocess stdout. Any leading/trailing whitespace is
            tolerated; the parser locates the JSON object (or the first
            top-level dict if multiple lines are present).

    Returns:
        Non-empty ``list[ServerMessage]``. Never returns ``None`` —
        unlike per-event parsers (claude / codex), this function
        already operates on the full subprocess output and so always
        produces *something* even on failure (an error event).
    """
    stripped = text.strip()
    if not stripped:
        return [
            ErrorResponse(
                type="error",
                message="Gemini CLI produced no output",
                code="gemini_empty_output",
            )
        ]

    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        return [
            ErrorResponse(
                type="error",
                message=f"Gemini output is not valid JSON: {exc.msg}",
                code="gemini_invalid_output",
            )
        ]

    if not isinstance(data, dict):
        return [
            ErrorResponse(
                type="error",
                message=(
                    "Gemini output schema requires a top-level object "
                    f"(got {type(data).__name__})"
                ),
                code="gemini_invalid_output",
            )
        ]

    # Pick the first model name we see as the session model label.
    # gemini-cli's stats.models is keyed by model name; we don't have
    # a session id from the CLI so the UI's vendor-label uses model.
    model_name = _first_model_name(data)

    out: list[ServerMessage] = [
        SessionStartedResponse(
            type="session_started",
            session_id="",
            model=model_name,
        ),
    ]

    err = data.get("error")
    if err:
        err_msg = (
            str(err.get("message", "Gemini error"))
            if isinstance(err, dict)
            else str(err)
        )
        out.append(
            ErrorResponse(
                type="error",
                message=err_msg,
                code="gemini_error",
            )
        )
        return out

    response_text = data.get("response", "")
    if not isinstance(response_text, str):
        # Defensive: response should be a string per docs; coerce
        # anything else to its repr to keep the wire shape valid.
        response_text = json.dumps(response_text)

    out.append(
        TextDeltaResponse(
            type="text_delta",
            text=response_text,
        )
    )
    # gemini-cli reports tokens only, per model, in data["stats"]["models"][...]["tokens"].
    out.append(TurnCompleteResponse(
        type="turn_complete",
        session_id="",
        duration_ms=0,
        usage=extract_gemini_usage(data),
    ))
    return out


def _first_model_name(data: dict[str, Any]) -> str:
    stats = data.get("stats")
    if not isinstance(stats, dict):
        return ""
    models = stats.get("models")
    if not isinstance(models, dict) or not models:
        return ""
    # Dict iteration order is insertion order in Python 3.7+; the first
    # key is whichever model gemini-cli logged first. Single-model runs
    # (the common case) trivially get the right one.
    return str(next(iter(models.keys())))


# ---------------------------------------------------------------------------
# Runner class
# ---------------------------------------------------------------------------


class GeminiCLIRunner:
    """Manages a Gemini CLI subprocess for one headless turn.

    Conforms to the :class:`Runner` protocol (T7.1, ADR-026).

    Two operational modes (mirroring T7.2.b for Claude, T7.3.a for Codex):

    - ``dev_mode=False`` (default) — read-only chat. Approval mode is
      whatever ``settings.gemini_approval_mode`` says (default
      ``"default"`` — interactive, but stdin=DEVNULL means any prompt
      will hang the turn → safe read-only fallback).
    - ``dev_mode=True`` — workspace task. ``--yolo`` skips every
      confirmation; ``--approval-mode`` is omitted.

    Approval flow is **not implementable** through gemini-cli's
    headless ``--output-format json``; see :meth:`answer_permission`.
    T7.4.c will replace the :meth:`run_turn` stub with real subprocess
    plumbing — gemini's single-object output requires a different
    pattern than Claude/Codex (await full completion, then parse one
    blob, then emit a synthesised event sequence).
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
        """Spawn ``gemini -p ... --output-format json`` and yield events.

        Pattern differs from Claude / Codex: gemini's `--output-format json`
        emits a single end-of-run JSON object, not a per-event stream.
        We therefore use ``proc.communicate()`` to await full completion
        + collect both pipes in one shot, then call
        :func:`parse_gemini_output` once on the captured stdout, then
        yield the synthesised event sequence in a single batch.

        On ``CancelledError`` propagates :meth:`cancel`. ``finally``
        block clears ``self._process``.
        """
        self._last_stderr = ""

        cmd = build_gemini_command(
            model=model or "",
            settings=self._settings,
            message=message,
            session_id=session_id,
            mcp_config_path=mcp_config_path,
            attachment_paths=attachment_paths,
            dev_mode=self._dev_mode,
        )

        self._log.info(
            "Starting gemini subprocess",
            cwd=project_path,
            session=session_id,
        )
        self._log.info("Gemini command", cmd=" ".join(cmd))

        self._process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            cwd=project_path,
        )

        try:
            stdout_bytes, stderr_bytes = await self._process.communicate()
        except asyncio.CancelledError:
            await self.cancel()
            raise
        finally:
            if stderr_bytes := locals().get("stderr_bytes"):
                self._last_stderr = stderr_bytes.decode("utf-8", errors="replace")
                if self._last_stderr.strip():
                    self._log.warning(
                        "Gemini stderr",
                        stderr=self._last_stderr[:2000],
                    )
            rc = self._process.returncode
            self._log.info("Gemini subprocess exited", returncode=rc)
            self._process = None

        text = stdout_bytes.decode("utf-8", errors="replace")
        msgs = parse_gemini_output(text)
        for msg in msgs:
            self._log.debug("Relay", msg_type=msg.get("type", "unknown"))
            yield msg

    async def interject(self, content: str, message_id: str = "") -> bool:
        """Never — this runner has no live turn to speak into.

        The Gemini CLI is spawned fresh per turn with ``stdin=DEVNULL``, so there is no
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

        Idempotent: no-op when no process is active. SIGTERM with a short grace
        before SIGKILL, reaping the subtree, same pattern as the other runners.

        ``confirm_within`` / ``escalate`` are accepted and ignored: those exist
        for the control protocol, where a cancel is a REQUEST the CLI may not
        read. Gemini is stopped by signalling the process, so the verdict comes
        from the exit status directly. Until :meth:`run_turn` actually spawns a
        process (T7.4.c), this is always a no-op.
        """
        if self._process is None:
            return CancelOutcome.NOTHING_TO_STOP
        if self._process.returncode is not None:
            return CancelOutcome.NOTHING_TO_STOP

        self._log.info("Cancelling gemini subprocess")
        if await terminate_process(self._process, grace=_CANCEL_SIGTERM_GRACE_SECONDS):
            return CancelOutcome.STOPPED
        self._log.warning("Cancel could not confirm the gemini subprocess exited")
        return CancelOutcome.UNCONFIRMED

    async def answer_permission(self, request_id: str, decision: str) -> None:
        """Resolve a pending permission_request from the assistant.

        **Not implemented for Gemini.** ``gemini --output-format json``
        does not surface approval prompts through the headless output
        stream — same upstream constraint as Codex's ``exec --json``
        (see knowledge note ``Codex exec --json has no approval channel
        — ADR-026 §3 divergence``). The bridge therefore launches Gemini
        with ``--yolo`` for workspace tasks (skip every confirmation)
        and ``--approval-mode default`` for read-only chat (interactive,
        but stdin=DEVNULL keeps it inert by construction).

        Raises:
            NotImplementedError: always — Gemini has no approval channel
                in the bridge's current execution mode.
        """
        msg = (
            "GeminiCLIRunner.answer_permission is not implementable for "
            "`gemini --output-format json`: the headless output does "
            "not carry approval prompts. Gemini is launched with "
            "`--yolo` (workspace task) or `--approval-mode default` + "
            "stdin=DEVNULL (read-only chat). Same divergence as Codex; "
            "see knowledge note `Codex exec --json has no approval "
            f"channel — ADR-026 §3 divergence`. (request_id={request_id!r}, "
            f"decision={decision!r})"
        )
        raise NotImplementedError(msg)

    async def answer_question(self, question_id: str, answer: str) -> bool:
        """Resolve a pending question_raised from the assistant.

        **Not implemented for Gemini.** Same upstream constraint as
        :meth:`answer_permission`: gemini headless mode does not pause
        for user clarification mid-turn through the output stream.

        Raises:
            NotImplementedError: always — see :meth:`answer_permission`.
        """
        msg = (
            "GeminiCLIRunner.answer_question is not implementable for "
            "`gemini --output-format json`: the headless output does "
            "not surface user-clarification prompts. "
            f"(question_id={question_id!r}, answer_len={len(answer)})"
        )
        raise NotImplementedError(msg)

    async def close(self) -> None:  # noqa: PLR6301 — protocol no-op
        """No persistent resources — Gemini spawns the CLI per turn."""
        return
