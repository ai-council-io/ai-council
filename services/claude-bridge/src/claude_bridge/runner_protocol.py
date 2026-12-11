"""Runner Protocol — abstract surface every vendor CLI runner must implement.

Defined by ADR-026 (Multi-backend vendor runners). The bridge interacts
with vendor CLIs (Claude Code, Codex, Gemini) only through this protocol;
implementations vary internally but emit the same `BridgeEvent`/`ServerMessage`
union outwards.

T7.1 ships the protocol seam. ClaudeCodeRunner is the first conforming
implementation (T7.1.b — `run` renamed to `run_turn`, stub
`answer_permission` / `answer_question` until the PreToolUse hook
plumbing arrives in T7.2). CodexRunner / GeminiCLIRunner conform to the
same protocol in T7.3 / T7.4.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from claude_bridge.protocol import ServerMessage

# Grace between SIGTERM and SIGKILL when a cancel has to signal the process.
SIGTERM_GRACE_SECONDS = 5.0


async def terminate_process(
    proc: asyncio.subprocess.Process, *, grace: float = SIGTERM_GRACE_SECONDS,
) -> bool:
    """SIGTERM, wait, then SIGKILL. True once the process is known to be gone.

    SIGTERM FIRST is the load-bearing part, not politeness: SIGKILL cannot be
    trapped, so a killed CLI never reaps its own tool children, and the kernel
    re-parents those grandchildren onto whatever PID 1 happens to be. That is
    the mechanism behind the 436-zombie incident, and it is why every stop path
    in this repo escalates rather than killing outright.

    This deliberately DUPLICATES ``ai_council_shared.subprocess_reap.reap``
    instead of importing it. This module is runner CORE: it ships to developer
    VMs in a slim bundle that does not contain ``ai_council_shared`` at all, and
    importing it here breaks every VM toolkit install at its pre-swap smoke test
    (enforced by ``test_runner_core_import_closure``). The duplication is held
    to the shared helper's behaviour by ``test_cancel_verdict`` and the reap
    module's own tests; if you change the escalation in one, change both.

    Never raises: this runs on cancellation and failure paths, where a second
    exception would displace the one being handled.
    """
    if proc.returncode is not None:
        return True

    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    with contextlib.suppress(TimeoutError, ProcessLookupError):
        await asyncio.wait_for(proc.wait(), timeout=grace)

    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(TimeoutError, ProcessLookupError):
            await asyncio.wait_for(proc.wait(), timeout=grace)

    return proc.returncode is not None


class CancelOutcome(enum.StrEnum):
    """What a cancel actually ACHIEVED — a verdict, not a boolean.

    Three values, because "we could not tell" must never be reported as
    "stopped". The control protocol is stream-json over stdin/stdout, and a CLI
    executing a tool is not reading its stdin, so an ``interrupt`` can be
    accepted by the pipe and read by nobody. That is not a rare edge: it is the
    state a turn is in for most of a long tool call, which is exactly when a
    person reaches for Stop.

    Only the doer's own observable behaviour may mint a proven verdict — here,
    the turn actually leaving the active state, or the process actually exiting.
    "We wrote the frame" proves nothing about the far end.
    """

    STOPPED = "stopped"
    """Proven: the turn is over — it left the active state, or the process exited."""

    UNCONFIRMED = "unconfirmed"
    """Unknown: the request was issued and nothing proved it took effect.

    The turn may still be running. A caller must not render this as success.
    """

    NOTHING_TO_STOP = "nothing_to_stop"
    """Proven: there was no live turn to cancel in the first place."""

    @property
    def proves_the_turn_is_over(self) -> bool:
        """Whether this verdict licenses telling a person the turn has ended.

        Split out so the distinction cannot quietly collapse into a truthiness
        check at some call site: ``UNCONFIRMED`` is the whole reason this is an
        enum rather than a bool.
        """
        return self is not CancelOutcome.UNCONFIRMED


@runtime_checkable
class Runner(Protocol):
    """Vendor-agnostic runner contract.

    Each vendor CLI (Claude Code, Codex, Gemini) wraps a subprocess that
    streams its own JSON dialect; the runner translates that into the
    bridge's `ServerMessage` union and yields events as they arrive.

    Methods MUST be async. The runner owns its subprocess lifecycle —
    `run_turn` spawns + tears down per call; `cancel` / `answer_*`
    interact with an in-flight subprocess.
    """

    async def run_turn(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None = None,
        system_prompt_override: str = "",
        permission_mode_override: str = "",
        project_name: str = "",
        model: str | None = None,
    ) -> AsyncIterator[ServerMessage]:
        """Spawn the vendor CLI for one conversation turn and yield events.

        The implementation is an async generator; callers consume it via
        ``async for msg in runner.run_turn(...)``. The subprocess is
        cleaned up when the iterator is exhausted, cancelled, or the
        ``cancel()`` method is called externally.

        Args:
            message: User-visible prompt text. Implementations are free
                to append vendor-specific framing (e.g. attachment XML
                tags, system prompts) before passing to the CLI.
            project_path: Filesystem path the runner CWD's into. Vendor
                CLIs read project context (CLAUDE.md, .codex.toml, etc.)
                from here.
            session_id: Vendor session id to resume; ``None`` for fresh
                conversation. Vocabulary is vendor-specific (Claude
                session_id, Codex thread id) — the bridge treats it as
                an opaque string.
            mcp_config_path: Path to the MCP config file the runner
                injects so the assistant can call AI Council tools.
                Format differs per vendor (Claude --mcp-config,
                ~/.codex/config.toml, ~/.gemini/settings.json) — runners
                translate as needed.
            attachment_paths: ``[(file_path, mime_type, name), ...]`` for
                user-attached files, or ``None``. Image vs file dispatch
                is vendor-specific.
            system_prompt_override: Mentor/worker dual-session — when
                non-empty, the runner uses this as the session's system
                prompt instead of its default framing. Claude maps it to
                ``--append-system-prompt``; Codex/Gemini ignore it for now.
            permission_mode_override: Mentor plan-approval — when non-empty,
                forces the vendor permission mode for this turn (e.g.
                ``"plan"`` for the plan-phase turn). Claude maps it to
                ``--permission-mode``; Codex/Gemini ignore it.
            project_name: The AI Council ``Project.name`` this turn analyzes.
                When non-empty the runner names it in the system prompt so the
                assistant passes ``project="<name>"`` to the AI Council MCP tools
                on the first call (the cwd is a clone dir named by UUID / a
                ``task-<id>`` stand, neither a valid project identifier). The AI
                Chat supplies it from the resolved session project; the workspace
                stand falls back to ``.claude/settings.json``. Claude-only;
                Codex/Gemini ignore it.

        Yields:
            Bridge ServerMessage events: text deltas, tool starts/results,
            permission requests, turn complete, errors, etc.
        """
        # Required for the generator protocol; yields nothing in the
        # signature stub. Real implementations override.
        if False:  # pragma: no cover - signature stub
            yield  # type: ignore[unreachable]

    async def cancel(
        self,
        *,
        confirm_within: float | None = None,
        escalate: bool = False,
    ) -> CancelOutcome:
        """Stop the active turn, and REPORT WHAT THAT ACHIEVED.

        No-op when nothing is active (idempotent). Implementations SHOULD prefer
        SIGTERM with a short grace window before SIGKILL, and MUST reap the
        subtree rather than the pid alone.

        ``confirm_within`` — seconds to wait for proof that the turn ended
        before answering. ``None`` (the default) issues the request and returns
        immediately with ``UNCONFIRMED``, which is what every cleanup-path
        caller wants: they are tearing the session down anyway and must not
        block. A user-initiated Stop passes a window, because the person is
        waiting for an answer and deserves a true one.

        ``escalate`` — when the window expires with the turn still running, fall
        back to signalling the process. Off by default so a persistent
        (workspace) session is not torn down by a request the CLI merely has not
        got to yet.

        The return value is a verdict about the far end, so it may only be
        minted from the doer's own behaviour. Returning ``STOPPED`` because a
        frame was written is the defect this signature exists to prevent.
        """
        return CancelOutcome.NOTHING_TO_STOP

    async def interject(self, content: str, message_id: str = "") -> bool:
        """Deliver a human message INTO the turn that is running right now.

        ``message_id`` names the message to the vendor CLI so it can report what it did with
        it; a runner that cannot be told, or cannot report, refuses an identified message.

        This is the human leaning over and speaking to the worker, so it must
        reach the session the worker is thinking in — not a queue that opens
        after the turn ends, by which time the correction is about the past.

        Returns True when the message went into a live turn. False means the
        runner has no in-flight turn to speak into (vendor CLIs that spawn a
        fresh subprocess per turn can never have one); the caller then decides
        between holding it for the next leg and submitting a new turn. Never
        raises for "no live turn" — that is an answer, not a failure.
        """
        return False

    async def answer_permission(self, request_id: str, decision: str) -> None:
        """Resolve a pending permission_request from the assistant.

        Called by the bridge when the UI sends an ``answer_permission``
        envelope. ``decision`` is "allow" or "deny" (validated upstream).
        ``request_id`` matches the runner-emitted PermissionRequestResponse.

        Vendor permission flows differ:
        - Claude Code: PreToolUse hook holds the tool call; the runner
          unblocks it via a local socket reply (T7.2).
        - Codex: approval policy ``on-request`` — runner writes decision
          to the CLI's prompt-response channel.
        - Gemini: inline confirmation — runner answers via its prompt
          channel.

        Implementations MUST be safe to call even if no matching request
        is in flight (idempotent / late-reply tolerant).
        """

    async def answer_question(self, question_id: str, answer: str) -> bool:
        """Resolve a pending question_raised from the assistant.

        Called by the bridge when the UI sends an ``answer_question``
        envelope. Empty ``answer`` is a valid response ("no additional
        context") per the wire contract (T6.7) and MUST NOT raise.

        Like ``answer_permission``, MUST be safe to call when no matching
        question is in flight — and MUST then return ``False``. Reporting
        success for an answer nobody was waiting for is how a card ends up
        claiming "checking…" for ever: the person did their part, the words
        went nowhere, and only the card knows the difference.
        """
        ...

    async def close(self) -> None:
        """Tear down any long-lived resources the runner holds (e.g. the
        persistent control-protocol session for claude-code, approach A).

        Called by the dispatcher when the TASK is torn down (delete_task /
        shutdown). MUST be idempotent and safe to call when nothing is open —
        runners with no persistent state (codex / gemini) implement it as a no-op.
        """
