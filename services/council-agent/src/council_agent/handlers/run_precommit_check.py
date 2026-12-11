"""``RunPreCommitCheck`` op handler (T8.2.d.2.d, ADR-035).

Runs the operator-resolved pre-commit check command (lint / test) on the
task's working tree and returns the exit code + combined output.

The command is a SHELL string (e.g. ``make lint && pytest -q``, pipes,
``&&``) run via ``sh -c`` in the task directory. This is intentional
arbitrary shell execution: the operator owns their own VM (the chat agent
already runs commands there), and the api-gateway gates the endpoint to the
task owner — so this is operator authority, not privilege escalation.

A non-zero exit code is a NORMAL RESULT (the linter/tests found something),
NOT an error — it rides back in the response for the UI to parse into a
Problems summary. Only validation / spawn failures populate
``PreCommitCheckOutcome.error``.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    RunPreCommitCheckRequest,
    RunPreCommitCheckResponse,
)

from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)


# Hard cap for check output. Lint/test output can be large on a failing run;
# 256 KiB is generous for a Problems summary while protecting Council from a
# pathological flood (a test suite dumping MBs of logs).
_MAX_OUTPUT_BYTES = 256 * 1024

# Wall-clock bound for the check command. A lint+test run should finish well
# under this (research: keep agent iteration < 2 min); 300s bounds a hanging
# command (an infinite-loop test, a command waiting on stdin) so it can't
# wedge the agent. The rag-side dispatch timeout is set LONGER (so Council
# waits for the agent's own bounded result rather than giving up first).
_DEFAULT_CHECK_TIMEOUT_SECONDS = 300.0

# Conventional "command timed out" exit code (matches coreutils ``timeout``).
_TIMEOUT_EXIT_CODE = 124

# Grace between SIGTERM and SIGKILL on a timed-out check (mirrors exec.py).
_SIGKILL_GRACE_SECONDS = 5.0

# Read chunk size while draining the pipe.
_READ_CHUNK = 64 * 1024


@dataclass
class PreCommitCheckOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse.

    ``error`` is set ONLY for validation / spawn failures. A command that
    runs and exits non-zero is a success at the RPC level (findings live in
    ``response.exit_code`` / ``response.output``).
    """

    response: RunPreCommitCheckResponse
    error: str = ""


def _make_error(error: str) -> PreCommitCheckOutcome:
    return PreCommitCheckOutcome(RunPreCommitCheckResponse(), error=error)


async def run_precommit_check(
    request: RunPreCommitCheckRequest,
    *,
    work_dir: Path,
) -> PreCommitCheckOutcome:
    """Run ``sh -c <command>`` in the task dir; return exit code + output."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return _make_error(task_id_err)

    command = request.command
    if not command or not command.strip():
        return _make_error("command is required")

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return _make_error(
            f"refusing to run check: target path {target_dir} resolved "
            f"outside work_dir {work_dir_resolved}"
        )
    if not target_dir.exists():
        return _make_error(f"task directory does not exist: {target_dir}")

    logger.info(
        "RunPreCommitCheck: starting",
        task_id=request.task_id, target_dir=str(target_dir),
        command_first_line=command.splitlines()[0] if command else "",
    )

    try:
        proc = await asyncio.create_subprocess_exec(
            "sh", "-c", command,
            cwd=str(target_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            # Own session/process group so a timeout can kill the whole tree
            # (a lint/test command spawns children).
            start_new_session=True,
        )
    except OSError as exc:
        # Failure to even spawn the shell (missing /bin/sh, perms) is a real
        # error, distinct from a command that ran and failed.
        return _make_error(f"failed to spawn pre-commit check: {exc}")

    try:
        output, exit_code, timed_out = await asyncio.wait_for(
            _capture(proc),
            timeout=_DEFAULT_CHECK_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        # Command exceeded the bound — kill the tree and surface a timeout
        # result (exit 124 + note). Still a RESULT, not an outcome.error: the
        # UI shows "check timed out" rather than an opaque RPC failure.
        await _terminate_process_group(proc)
        partial = await _read_capped(proc)
        note = f"[pre-commit check timed out after {int(_DEFAULT_CHECK_TIMEOUT_SECONDS)}s]"
        output = f"{partial}\n{note}" if partial else note
        exit_code = _TIMEOUT_EXIT_CODE
        timed_out = True

    logger.info(
        "RunPreCommitCheck: completed",
        task_id=request.task_id, exit_code=exit_code,
        output_bytes=len(output), timed_out=timed_out,
    )
    return PreCommitCheckOutcome(
        RunPreCommitCheckResponse(exit_code=exit_code, output=output),
    )


async def _capture(proc: asyncio.subprocess.Process) -> tuple[str, int, bool]:
    """Drain ``proc`` stdout fully (keep up to the cap, discard the rest) then
    wait for exit. Draining past the cap is what avoids the pipe deadlock —
    if we stopped reading, the child would block on a full pipe and never exit.
    Returns ``(output, exit_code, timed_out=False)``.
    """
    output = await _read_capped(proc)
    await proc.wait()
    exit_code = proc.returncode if proc.returncode is not None else -1
    return output, exit_code, False


async def _read_capped(proc: asyncio.subprocess.Process) -> str:
    """Read stdout to EOF, keeping at most ``_MAX_OUTPUT_BYTES`` but ALWAYS
    draining the pipe (read-and-discard past the cap) so the child can't block.
    """
    if proc.stdout is None:
        return ""
    kept = bytearray()
    truncated = False
    while True:
        chunk = await proc.stdout.read(_READ_CHUNK)
        if not chunk:
            break
        if len(kept) < _MAX_OUTPUT_BYTES:
            room = _MAX_OUTPUT_BYTES - len(kept)
            kept += chunk[:room]
            if len(chunk) > room:
                truncated = True
        else:
            # Past the cap — discard, but keep reading so the child never
            # blocks on a full pipe (this is the deadlock guard).
            truncated = True
    text = kept.decode("utf-8", errors="replace")
    return text + "\n[truncated]" if truncated else text


async def _terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the process group, SIGKILL after a grace period (mirrors exec.py)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError as exc:  # pragma: no cover — agent owns its children
        logger.warning("RunPreCommitCheck: SIGTERM denied", pid=proc.pid, error=str(exc))
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), timeout=_SIGKILL_GRACE_SECONDS)
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        await proc.wait()


# `subprocess` re-export keeps the module's import surface searchable
# (mirrors the convention in `exec.py` / `commit.py`); the actual subprocess
# use is all async.
_ = subprocess

__all__ = ["PreCommitCheckOutcome", "run_precommit_check"]
