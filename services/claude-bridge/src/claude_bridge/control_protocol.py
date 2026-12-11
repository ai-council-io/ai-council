"""Bidirectional stream-json control-protocol session (Mode 5).

Drives a `claude --input-format stream-json --output-format stream-json
--permission-prompt-tool stdio` subprocess the way the Agent SDK does: send an
``initialize`` handshake + user messages over stdin, read stream-json events AND
``control_request`` (``can_use_tool``) frames from stdout, and answer each
``can_use_tool`` with a ``control_response`` over stdin.

Empirically proven (see KB "headless-claude-code-human-in-the-loop-control-protocol-mode-5"):
the CLI sends a ``can_use_tool`` control_request for EVERY tool — including the
otherwise-headless-broken ``AskUserQuestion`` and ``ExitPlanMode`` — and waits
INDEFINITELY (no timeout) for the harness's response. The harness answers with:
  - ``{"behavior":"allow"}`` / ``{"behavior":"allow","updatedInput":{...}}``
  - ``{"behavior":"deny","message":"..."}``
AskUserQuestion is "answered" by returning ``allow`` with
``updatedInput={...input, "answers": {question_text: chosen_label}}``;
ExitPlanMode is approved with ``allow`` (or rejected with ``deny+message``).

This module is **pure transport + coordination** — it knows nothing about
permission policy, mentors, questions, or the UI. The caller injects a single
``on_can_use_tool(tool_name, tool_input) -> response_dict`` callback that owns ALL
branching (question vs plan vs server-side permission). That keeps the bridge
vendor-/policy-agnostic and makes this unit testable against in-memory streams.

Concurrency: each ``can_use_tool`` is handled in its own task so the reader keeps
draining stdout (the CLI can fire parallel tool calls). ``pending_decisions``
exposes how many human/decider waits are in flight so the runner's idle-timeout
watchdog can stand down while a human is answering.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol

from claude_bridge.live_turn_input import LiveTurnInput
from claude_bridge.protocol import ErrorResponse, ServerMessage

logger = logging.getLogger(__name__)


# Fail-closed default if the injected callback raises — deny the tool with a
# clear reason rather than silently allowing it.
_FAIL_CLOSED: dict[str, Any] = {
    "behavior": "deny",
    "message": "permission callback error — denied (fail-closed)",
}


# ServerMessage ``type``s that mean the assistant actually did something this
# turn (text, reasoning, or a tool call). Used to tell a REAL terminal
# ``result`` (one that follows assistant work) from a content-less leading
# ``result`` that arrives before the answer (a ``--resume`` echo, or a
# retry/refresh artifact) — see ``events``.
_CONTENT_MSG_TYPES: frozenset[str] = frozenset({
    # Streaming deltas + tool activity from the real parser…
    "text_delta", "thinking_delta", "narration", "tool_start", "tool_result",
    # …and a full (non-streaming) assistant message — the real parser maps
    # tool_use blocks to ``tool_start`` and text to ``text_delta``, but a bare
    # ``assistant`` frame still means the model is responding (and the test
    # parse_line yields it verbatim).
    "assistant",
})

# Safety bound: how many content-less ``result`` frames we'll defer past before
# any assistant content. Normally one (a single echo / retry artifact); if more
# arrive we stop deferring and terminate so a genuinely empty turn can't loop.
_MAX_SKIPPED_LEADING_RESULTS = 3

# Backstop wait (seconds) for the deferred-result probe when the session has NO
# stdout idle timeout configured (``claude_stdout_idle_timeout_seconds=0``).
# While holding a content-less ``result`` we wait this long for more output: if
# the real answer follows, the held result was spurious; if nothing follows, it
# was the genuine terminal. When an idle timeout IS configured we use that (it
# is exactly "how long claude may be silent while working"), so this only guards
# the idle-disabled config from hanging an empty turn forever.
_HELD_RESULT_BACKSTOP_SECONDS = 60.0


class _LineReader(Protocol):
    async def readline(self) -> bytes: ...


class _LineWriter(Protocol):
    def write(self, data: bytes) -> None: ...
    async def drain(self) -> None: ...


# Injected decision callback: given the tool name + input, return the
# control_response `response` dict (allow/deny[/updatedInput]).
OnCanUseTool = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

# Injected stream-json line parser (the runner's ``parse_stream_line``).
# Injected (rather than imported) to avoid an import cycle with
# claude_code_runner and to keep this unit testable in isolation.
ParseLine = Callable[[str], list[ServerMessage] | None]


class ControlProtocolSession:
    """One claude turn driven over the bidirectional control protocol."""

    def __init__(
        self,
        *,
        reader: _LineReader,
        writer: _LineWriter,
        on_can_use_tool: OnCanUseTool,
        parse_line: ParseLine,
        idle_timeout: float = 0,
        tool_idle_timeout: float = 0,
        log: logging.Logger | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._on_can_use_tool = on_can_use_tool
        self._parse_line = parse_line
        # Idle watchdog: kill a silent subprocess after this many seconds with
        # no stdout — BUT stand down while a can_use_tool is awaiting a decision
        # (a human answering a question / approving a plan is legitimately
        # silent, not hung). 0 disables.
        self._idle_timeout = idle_timeout
        # Same stand-down, second cause: a running TOOL is silent too, and may run far
        # longer than the idle window (a build, a test suite) — so it gets its own,
        # generous but finite ceiling (knowledge/decision/ae9d8e4dd4ef4bd49fb3c7ecc2804c0e).
        # 0 = wait indefinitely while a tool is in flight.
        self._tool_idle_timeout = tool_idle_timeout
        self.turn_input = LiveTurnInput()
        self._log = log or logger
        self._write_lock = asyncio.Lock()
        self._req_counter = 0
        self._handlers: set[asyncio.Task[None]] = set()
        self._pending_decisions = 0
        # Tool calls started but not yet resolved, by ``tool_use_id``. A set (not
        # a counter) so a duplicated or unmatched result cannot drive it negative
        # and silently re-arm the watchdog under a running build.
        self._tools_in_flight: set[str] = set()

    @property
    def pending_decisions(self) -> int:
        """How many ``can_use_tool`` decisions are awaiting the callback (e.g. a
        human). The runner's idle-timeout watchdog uses this to avoid killing a
        subprocess that is legitimately paused on a human question / plan."""
        return self._pending_decisions

    def _track_tool_lifecycle(self, msg: ServerMessage) -> None:
        """Follow tool_start/tool_result so the watchdog knows when silence is work.

        Keyed by ``tool_use_id`` rather than counted: the CLI can repeat a result
        or emit one for a start we never saw, and a counter would drift negative
        and re-arm the watchdog underneath a running build — the exact failure
        this exists to prevent.
        """
        mtype = msg.get("type")
        if mtype not in ("tool_start", "tool_result"):
            return
        tool_use_id = msg.get("tool_use_id") or ""
        if not isinstance(tool_use_id, str) or not tool_use_id:
            # No id to correlate on. Track nothing rather than guess: a wrong
            # entry would suspend the watchdog forever.
            return
        if mtype == "tool_start":
            self._tools_in_flight.add(tool_use_id)
        else:
            self._tools_in_flight.discard(tool_use_id)

    @property
    def tools_in_flight(self) -> int:
        """Tool calls started and not yet resolved (read by tests and logs)."""
        return len(self._tools_in_flight)

    def _next_id(self, prefix: str) -> str:
        self._req_counter += 1
        return f"{prefix}_{self._req_counter}"

    async def _write(self, obj: dict[str, Any]) -> None:
        data = (json.dumps(obj) + "\n").encode("utf-8")
        async with self._write_lock:
            self._writer.write(data)
            await self._writer.drain()

    async def send_initialize(self) -> None:
        """Send the control-protocol ``initialize`` handshake. Required before
        the CLI will route ``can_use_tool`` requests to us."""
        await self._write({
            "type": "control_request",
            "request_id": self._next_id("req_init"),
            "request": {"subtype": "initialize", "hooks": None},
        })

    async def send_user_message(self, content: str) -> None:
        """Send a user turn over stdin (stream-json ``user`` message)."""
        await self._write({
            "type": "user",
            "message": {"role": "user", "content": content},
        })

    async def open_turn(self, content: str) -> None:
        """Send a turn's first message and open its interjection window.

        Until the turn's events run out there IS something to speak into: ``speak``
        writes another user message onto the same stdin and the CLI takes it inside
        the work in progress (``live_turn_input``).
        """
        await self.send_user_message(content)
        self.turn_input.open()

    async def speak(self, content: str, message_id: str = "") -> bool:
        """Say a person's message into the running turn. True when it was written.

        Deliberately NOT an interrupt: the person is redirecting the work, not
        stopping it. ``message_id`` travels as the message's ``uuid`` so the CLI
        reports what it did with it; a failed write reads as "not delivered", so
        the caller can run the message as a turn of its own instead of losing it.
        """
        if not content.strip() or not self.turn_input.admit(message_id):
            return False
        frame: dict[str, Any] = {"type": "user", "message": {"role": "user", "content": content}}
        if message_id:
            frame["uuid"] = message_id
        try:
            await self._write(frame)
        except Exception:
            self.turn_input.withdraw(message_id)
            self._log.warning("a message could not reach the live turn", exc_info=True)
            return False
        self._log.info("Said a person's message into the live turn (id=%s)", message_id or "-")
        return True

    async def set_permission_mode(self, mode: str) -> None:
        """Switch the permission mode mid-session (e.g. ``plan`` → ``default``
        between the plan and execute turns of a persistent session) WITHOUT
        respawning. Fire-and-forget: stdin order is preserved by the write lock,
        so the CLI applies it before the next ``send_user_message``."""
        await self._write({
            "type": "control_request",
            "request_id": self._next_id("req_setmode"),
            "request": {"subtype": "set_permission_mode", "mode": mode},
        })

    async def interrupt(self) -> None:
        """Interrupt the in-flight turn (cancel) without tearing down the session.

        The next ``result`` then ends the turn even with a message still queued:
        the CLI would run it right after the stop, but the person asked to stop.
        """
        self.turn_input.stop()
        await self._write({
            "type": "control_request",
            "request_id": self._next_id("req_interrupt"),
            "request": {"subtype": "interrupt"},
        })

    async def events(
        self, *, defer_resultless_before_content: bool = True,
    ) -> AsyncIterator[ServerMessage]:
        """Async-iterate parsed ``ServerMessage`` events from stdout.

        ``control_request``/``can_use_tool`` frames are intercepted (handled in a
        background task that answers over stdin) and NOT yielded; everything else
        is parsed via the injected ``parse_line`` and yielded to the caller.
        Returns when stdout hits EOF.

        ``--input-format stream-json`` makes claude a PERSISTENT session: after a
        turn's ``result`` it waits for the next user message rather than exiting.
        We drive one turn per call, so we normally stop at ``result`` — unless a
        message said into the turn (``speak``) has not been started by the CLI yet:
        then the CLI answers it next in the same process, and the read goes on to
        that answer (``live_turn_input``).

        ``defer_resultless_before_content`` (the answer-loss guard): a ``result``
        that arrives BEFORE any assistant content this turn is NOT trusted as the
        terminal. It can be a ``--resume`` echo (claude replays the resumed
        session's prior result) or a refresh/retry artifact — and breaking on it
        ends the turn before the real answer, dropping the ``assistant_text`` and
        bleeding it into the next turn (observed live). Instead we HOLD such a
        result: if more output follows, it was spurious — drop it and read through
        to the REAL answer; if nothing follows within the idle window, it WAS the
        terminal — yield it and end. A normal turn (content, then result) is
        unaffected: ``saw_content`` is already true, so its result terminates
        immediately. Bounded by ``_MAX_SKIPPED_LEADING_RESULTS``.

        Two content-less results are NOT held, because the CLI has said the turn is
        over and then waits on stdin (``_holds``): the one after its own API-error
        message (``is_api_error_message``, e.g. a dead sign-in — holding it cost the
        whole idle window, 300 s per AI Chat turn in prod, 2026-09-18), and the one
        after our interrupt (a Stop before the first word — held, the runner took
        the interrupt as ignored and killed the process, 2026-11-10). What this does
        not cover: a CLI that ends a turn in an error WITHOUT that message still
        waits out the window, because nothing then tells a failed turn from an echo.
        """
        saw_content = False
        # The CLI announced it gave up on the API call: its next result is the end.
        cli_gave_up = False
        held_result: str | None = None  # a content-less result pending spurious-vs-terminal
        skipped = 0

        def _read_timeout() -> float | None:
            # While holding a content-less result, always use a bounded wait so a
            # genuinely empty turn can't hang (even when the idle watchdog is off).
            if held_result is not None:
                return self._idle_timeout if self._idle_timeout > 0 else _HELD_RESULT_BACKSTOP_SECONDS
            # A human decision in flight: silence is EXPECTED while the user
            # answers, and there is no useful ceiling on a person.
            if self._pending_decisions:
                return None
            # A TOOL in flight: silence is expected too, but a tool CAN wedge, so
            # bound it generously rather than not at all.
            if self._tools_in_flight:
                return self._tool_idle_timeout or None
            if self._idle_timeout > 0:
                return self._idle_timeout
            return None

        try:
            while True:
                timeout = _read_timeout()
                try:
                    if timeout is not None:
                        raw = await asyncio.wait_for(
                            self._reader.readline(), timeout=timeout,
                        )
                    else:
                        raw = await self._reader.readline()
                except TimeoutError:
                    for m in self._silence(held_result):
                        yield m
                    break
                if not raw:
                    # EOF. A held content-less result was the terminal.
                    if held_result is not None:
                        for m in self.turn_input.final(self._parse_line(held_result) or []):
                            yield m
                    break
                text = raw.decode("utf-8", errors="replace")
                stripped = text.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError:
                    obj = None
                obj_type = obj.get("type") if isinstance(obj, dict) else None
                self.turn_input.observe(obj)
                # Any real output after a held content-less result proves it was
                # spurious (echo / retry artifact) — drop it and process this line.
                if held_result is not None:
                    skipped += 1
                    self._log.info(
                        "control-protocol: dropping content-less leading result "
                        "(spurious — echo/retry) — skipped=%s",
                        skipped,
                    )
                    held_result = None
                if obj_type == "control_request":
                    self._dispatch_control_request(obj)  # type: ignore[arg-type]
                    continue
                if obj_type == "assistant" and isinstance(obj, dict) and obj.get(
                    "is_api_error_message",
                ) is True:
                    cli_gave_up = True
                if obj_type == "result":
                    if defer_resultless_before_content and self._holds(
                        saw_content=saw_content, cli_gave_up=cli_gave_up, skipped=skipped,
                    ):
                        held_result = text  # not trusted yet: spurious or terminal is decided later
                        continue
                    final = self.turn_input.settle(self._parse_line(self.turn_input.as_asked(obj, text)) or [])
                    if final is None:
                        continue  # a message said into the turn is still to be answered
                    for m in final:
                        yield m
                    break
                # Ordinary content/system event.
                msgs = self._parse_line(text)
                if msgs:
                    for m in msgs:
                        if m.get("type") in _CONTENT_MSG_TYPES:
                            saw_content = True
                        self._track_tool_lifecycle(m)
                        yield m
        finally:
            self.turn_input.close()
            await self._drain_handlers()

    def _holds(self, *, saw_content: bool, cli_gave_up: bool, skipped: int) -> bool:
        """Is a ``result`` held back as a possible ``--resume`` echo (see ``events``)?

        Not once the turn has content, and not when the CLI has said the turn is over: after the
        API error it gave up on, or in answer to the interrupt we sent.
        """
        return (
            not saw_content
            and not cli_gave_up
            and not self.turn_input.stopping
            and skipped < _MAX_SKIPPED_LEADING_RESULTS
        )

    def _silence(self, held_result: str | None) -> list[ServerMessage]:
        """What a read that timed out ends the turn with.

        A held content-less result was the GENUINE terminal (a truly empty turn). Otherwise the
        silence that expired is named: "Claude is unresponsive" over a 30-minute image build sent
        the last reader hunting the wrong fault entirely.
        """
        if held_result is not None:
            return self.turn_input.final(self._parse_line(held_result) or [])
        if self._tools_in_flight:
            detail = (
                f"a tool has been running for {self._tool_idle_timeout}s without "
                f"finishing ({len(self._tools_in_flight)} in flight)"
            )
        else:
            detail = f"no output for {self._idle_timeout}s"
        self._log.warning("control-protocol idle timeout — terminating (%s)", detail)
        return self.turn_input.final([ErrorResponse(
            type="error",
            message=(
                f"Claude was terminated: {detail}. If it was running a legitimately long "
                f"command, raise the tool ceiling; otherwise try again."
            ),
            code="stdout_timeout",
        )])

    def _dispatch_control_request(self, obj: dict[str, Any]) -> None:
        request = obj.get("request") or {}
        subtype = request.get("subtype")
        request_id = str(obj.get("request_id", ""))
        if subtype == "can_use_tool":
            # Increment SYNCHRONOUSLY here (not inside the handler task) so the
            # reader loop's idle-watchdog sees a pending decision before its next
            # readline — otherwise the handler task hasn't run yet and the
            # watchdog could trip mid-human-wait (race).
            self._pending_decisions += 1
            task = asyncio.create_task(self._handle_can_use_tool(obj))
            self._handlers.add(task)
            task.add_done_callback(self._handlers.discard)
            return
        # We don't host SDK MCP servers / hooks over the control channel — ack
        # unknown control subtypes with an empty success so the CLI isn't wedged.
        self._log.debug("control_request ignored subtype=%s", subtype)
        task = asyncio.create_task(self._respond(request_id, {}))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def _handle_can_use_tool(self, obj: dict[str, Any]) -> None:
        request = obj.get("request") or {}
        request_id = str(obj.get("request_id", ""))
        tool_name = str(request.get("tool_name", ""))
        tool_input = request.get("input")
        if not isinstance(tool_input, dict):
            tool_input = {}
        # pending_decisions was incremented synchronously in
        # _dispatch_control_request (race-free for the idle watchdog); we only
        # decrement here when the decision is resolved.
        try:
            response = await self._on_can_use_tool(tool_name, tool_input)
            if not isinstance(response, dict) or "behavior" not in response:
                self._log.error(
                    "on_can_use_tool returned a non-decision for tool=%s; deny",
                    tool_name,
                )
                response = _FAIL_CLOSED
        except asyncio.CancelledError:
            raise
        except Exception:
            self._log.exception(
                "on_can_use_tool raised for tool=%s; deny (fail-closed)", tool_name,
            )
            response = _FAIL_CLOSED
        finally:
            self._pending_decisions -= 1
        await self._respond_can_use_tool(request_id, response)

    async def _respond_can_use_tool(
        self, request_id: str, response: dict[str, Any],
    ) -> None:
        await self._write({
            "type": "control_response",
            "response": {
                "subtype": "success",
                "request_id": request_id,
                "response": response,
            },
        })

    async def _respond(self, request_id: str, response: dict[str, Any]) -> None:
        await self._respond_can_use_tool(request_id, response)

    async def _drain_handlers(self) -> None:
        """Cancel + await any in-flight can_use_tool handlers (on EOF/teardown)."""
        for task in list(self._handlers):
            if not task.done():
                task.cancel()
        for task in list(self._handlers):
            with contextlib.suppress(BaseException):
                await task
        self._handlers.clear()
