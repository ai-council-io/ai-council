"""``Exec`` op handler (T4.5, ADR-025).

Replaces the T3.5.c stub. Spawns a whitelisted command in the task's
stand directory, streams stdout/stderr back to Council as
``ExecLogLine`` frames, and returns a terminal ``ExecResponse`` with
the subprocess exit code, signalled flag, and wall-clock duration.

Streaming model
---------------

Per the proto contract (``council_agent.proto`` file-level doc), an
Exec request produces:

  * Zero-or-more ``ExecLogLine`` frames carrying the same ``request_id``
    as the request, interleaved on the bidi stream during execution.
  * Exactly one terminal ``RpcResponse`` with ``request_id`` matching
    the request, branch=``exec`` populated with the ``ExecResponse``.

The handler is given the ``send`` callback (so it can emit log frames
mid-flight) and the ``request_id`` (so it can stamp those frames). The
dispatcher emits the terminal ``RpcResponse`` as it does for every op.

Whitelist
---------

Council enforces the canonical command whitelist server-side; this
handler applies a defence-in-depth whitelist of its own. Operators can
extend the agent's whitelist via the optional ``extra_whitelist``
parameter (wired via ``Settings.exec_whitelist_extra``) without
modifying source — useful for project-specific build commands the
default set doesn't anticipate.

Timeout + signals
-----------------

The subprocess runs in its own session (``start_new_session=True``)
so we can target the entire process group on cancellation. On
``timeout_seconds`` elapsed:

  1. SIGTERM the process group — gives the foreground process plus any
     children it spawned a chance to clean up.
  2. Wait up to ``_SIGKILL_GRACE_SECONDS`` (5s) for the foreground
     process to exit.
  3. SIGKILL the process group as a last resort.

The terminal ``ExecResponse.signalled`` is True iff the subprocess
exited via signal (negative ``returncode`` in subprocess vocabulary);
``exit_code`` carries the absolute exit code (or 128+signal for
signal exits, mirroring shell convention).
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    ExecLogLine,
    ExecRequest,
    ExecResponse,
    LogStream,
)

from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)


SendCallback = Callable[[AgentMessage], Awaitable[None]]


# Default agent timeout when the request leaves it unset (proto default 0).
# Matches the proto doc: "0 = agent default (currently 600s)".
_DEFAULT_TIMEOUT_SECONDS = 600

# Grace period between SIGTERM and SIGKILL on a timed-out subprocess.
_SIGKILL_GRACE_SECONDS = 5.0

# Hard cap on a single ExecLogLine's ``line`` field. Lines longer than
# this are truncated with a marker so the UI doesn't have to parse a
# multi-megabyte build log line as one record. Real builds rarely emit
# a single line above 64 KiB.
_MAX_LINE_BYTES = 64 * 1024


# Default whitelist — small set of well-known dev commands. Operators
# extend via ``Settings.exec_whitelist_extra``; Council enforces the
# canonical policy server-side.
_DEFAULT_WHITELIST_PATTERNS: tuple[str, ...] = (
    # git read-only commands + a few harmless write paths used by the
    # ``Refresh`` and ``Pull`` UI buttons.
    r"^git\s+(status|diff|log|show|rev-parse|branch|fetch|remote|config\s+--get|describe)(\s.*)?$",
    # make + targets.
    r"^make(\s+\S+)*$",
    # JS/TS package managers.
    r"^(npm|pnpm|yarn)\s+(test|run|install|ci|build)(\s.*)?$",
    # Python testing.
    r"^pytest(\s.*)?$",
    # uv-managed python invocation.
    r"^uv\s+run\s+\S.*$",
    r"^python\s+-m\s+\S.*$",
    # Cargo / Go subset (read-only-ish).
    r"^cargo\s+(check|build|test|fmt|clippy)(\s.*)?$",
    r"^go\s+(build|test|vet|fmt|run)(\s.*)?$",
)


@dataclass
class ExecOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: ExecResponse
    error: str = ""


def _compile_whitelist(extra: Sequence[str] = ()) -> tuple[re.Pattern[str], ...]:
    """Compile default + caller-supplied patterns into a single tuple."""
    return tuple(
        re.compile(pat) for pat in (*_DEFAULT_WHITELIST_PATTERNS, *extra)
    )


def _command_allowed(
    command: str, whitelist: tuple[re.Pattern[str], ...],
) -> bool:
    return any(p.match(command) for p in whitelist)


async def exec_command(
    request: ExecRequest,
    *,
    work_dir: Path,
    send: SendCallback,
    request_id: str,
    extra_whitelist: Sequence[str] = (),
    _now: Callable[[], float] = time.monotonic,
    _now_unix_nanos: Callable[[], int] = time.time_ns,
) -> ExecOutcome:
    """Run one command in the task's stand dir; stream logs; return exit code."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return ExecOutcome(ExecResponse(), error=task_id_err)
    command = request.command.strip()
    if not command:
        return ExecOutcome(ExecResponse(), error="command is required")

    whitelist = _compile_whitelist(extra_whitelist)
    if not _command_allowed(command, whitelist):
        return ExecOutcome(
            ExecResponse(),
            error=(
                f"command not allowed by agent whitelist: {command!r} "
                "(operators extend via Settings.exec_whitelist_extra)"
            ),
        )

    # Parse the command before touching the filesystem — caller-input
    # validation should fail loud before world-state checks; otherwise a
    # malformed command in a missing dir reports the wrong error first.
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return ExecOutcome(
            ExecResponse(),
            error=f"command failed to parse: {exc}",
        )
    if not argv:
        return ExecOutcome(ExecResponse(), error="command parsed to empty argv")

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return ExecOutcome(
            ExecResponse(),
            error=(
                f"refusing to exec: target path {target_dir} resolved "
                f"outside work_dir {work_dir_resolved}"
            ),
        )
    if not target_dir.exists():
        return ExecOutcome(
            ExecResponse(),
            error=f"task directory does not exist: {target_dir}",
        )

    timeout = (
        request.timeout_seconds
        if request.timeout_seconds > 0
        else _DEFAULT_TIMEOUT_SECONDS
    )

    logger.info(
        "Exec: spawning",
        task_id=request.task_id, command=command,
        target_dir=str(target_dir), timeout=timeout, request_id=request_id,
    )

    started = _now()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(target_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Own session → killable as a process group on timeout.
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return ExecOutcome(
            ExecResponse(),
            error=f"executable not found: {argv[0]!r}: {exc}",
        )
    except OSError as exc:
        return ExecOutcome(
            ExecResponse(),
            error=f"failed to spawn subprocess: {exc}",
        )

    # Stream stdout + stderr concurrently as ExecLogLine frames.
    assert proc.stdout is not None  # noqa: S101 — PIPEd above
    assert proc.stderr is not None  # noqa: S101 — PIPEd above
    pump_tasks = [
        asyncio.create_task(
            _pump_stream(
                stream=proc.stdout, log_stream=LogStream.STDOUT,
                send=send, request_id=request_id,
                now_unix_nanos=_now_unix_nanos,
            ),
        ),
        asyncio.create_task(
            _pump_stream(
                stream=proc.stderr, log_stream=LogStream.STDERR,
                send=send, request_id=request_id,
                now_unix_nanos=_now_unix_nanos,
            ),
        ),
    ]

    signalled = False
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except TimeoutError:
        signalled = True
        await _terminate_process_group(proc)

    # Flush remaining log lines from both pipes before reporting done.
    await asyncio.gather(*pump_tasks, return_exceptions=True)

    rc = proc.returncode
    duration_nanos = int((_now() - started) * 1e9)
    if rc is None:
        # Defence-in-depth: ``wait`` should have populated returncode.
        # If not, mark as signalled and report -1 so the upstream
        # workflow can branch on a clear sentinel.
        rc = -1
        signalled = True

    # Subprocess vocabulary: rc < 0 means signalled by -rc. Translate
    # to shell convention (128 + signal) so Council UI can render
    # "exited with 137 (SIGKILL)" without a sign-flip surprise.
    if rc < 0:
        signalled = True
        exit_code = 128 + (-rc)
    else:
        exit_code = rc

    logger.info(
        "Exec: completed",
        task_id=request.task_id, exit_code=exit_code, signalled=signalled,
        duration_seconds=round(duration_nanos / 1e9, 3),
        request_id=request_id,
    )

    return ExecOutcome(
        ExecResponse(
            exit_code=exit_code,
            signalled=signalled,
            duration_nanos=duration_nanos,
        ),
    )


async def _pump_stream(
    *,
    stream: asyncio.StreamReader,
    log_stream: LogStream,
    send: SendCallback,
    request_id: str,
    now_unix_nanos: Callable[[], int],
) -> None:
    """Read ``stream`` line-by-line and send each as an ``ExecLogLine``.

    Uses ``readline`` rather than ``read(1)`` so the agent doesn't
    fragment stdout into per-byte frames. Long lines (>``_MAX_LINE_BYTES``)
    are truncated with a ``[truncated]`` marker rather than split — the
    UI handles truncation more gracefully than out-of-order chunks.
    """
    while True:
        try:
            raw = await stream.readline()
        except (asyncio.LimitOverrunError, ValueError):
            # asyncio's StreamReader raises when a single line exceeds
            # the read buffer (~64KiB by default). Drain forward and
            # emit a truncated frame so the line still surfaces.
            raw = await _drain_until_newline(stream)
        if not raw:
            return  # EOF on this stream

        text = raw.decode("utf-8", errors="replace").rstrip("\n").rstrip("\r")
        if len(text.encode("utf-8")) > _MAX_LINE_BYTES:
            text = text[:_MAX_LINE_BYTES] + " [truncated]"
        await send(
            AgentMessage(
                exec_log=ExecLogLine(
                    request_id=request_id,
                    stream=log_stream,
                    line=text,
                    at_unix_nanos=now_unix_nanos(),
                ),
            ),
        )


async def _drain_until_newline(stream: asyncio.StreamReader) -> bytes:
    """Read raw bytes from ``stream`` until LF or EOF, ignoring buffer caps.

    ``read(_MAX_LINE_BYTES)`` reads up to that many bytes without the
    LF requirement; we use it as a safety net when ``readline`` raised
    a buffer-overrun. The result is byte-truncated to the cap regardless
    of whether a real LF is found.
    """
    chunk = await stream.read(_MAX_LINE_BYTES)
    if not chunk:
        return b""
    # Drop everything past the first LF if any survived in this chunk.
    nl_idx = chunk.find(b"\n")
    return chunk[: nl_idx + 1] if nl_idx >= 0 else chunk


async def _terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the subprocess's process group, then SIGKILL after a grace period."""
    pid = proc.pid
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        # Already exited between timeout-fire and our reach for it.
        return
    except PermissionError as exc:  # pragma: no cover — agent owns its children
        logger.warning("Exec: SIGTERM denied", pid=pid, error=str(exc))

    try:
        await asyncio.wait_for(proc.wait(), timeout=_SIGKILL_GRACE_SECONDS)
        return
    except TimeoutError:
        pass

    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except PermissionError as exc:  # pragma: no cover
        logger.warning("Exec: SIGKILL denied", pid=pid, error=str(exc))
    # Final wait — at this point the process is being torn down.
    try:
        await asyncio.wait_for(proc.wait(), timeout=_SIGKILL_GRACE_SECONDS)
    except TimeoutError:  # pragma: no cover — uninterruptible kernel state
        logger.error("Exec: process did not exit after SIGKILL", pid=pid)
