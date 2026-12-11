"""A timed-out host job stops its whole subtree, not just the process it spawned.

`claude -p` with `--mcp-config` spawns MCP servers; they are ITS children, not
ours. `proc.kill()` sends SIGKILL, which cannot be trapped, so the parent never
reaps them — they survive with a dead parent and are re-parented to PID 1 of
whatever namespace they are in. That is the mechanism behind the 436 zombie
`git` processes measured under the orchestrator on 2026-08-10.

That incident's fix converted ten call sites and deliberately left this service
out, with the reason written down: *"Many hold processes alive on purpose — long
vendor-CLI streams, dev servers — so blanket conversion would cut them off. The
helper is available; each call site needs its own reading."*

This is that reading. `_spawn_agent` is a ONE-SHOT spawn bounded by
`asyncio.wait_for`; it holds nothing alive on purpose. It is in the class the
convention targets, and it carries the incident's second defect too — only
`TimeoutError` was handled, so a cancelled Temporal activity left the CLI
running with nobody to stop it.

Two things about the shape of these tests, both learned by getting them wrong:

* **A real process tree, not a mock.** The question is what the OS is left
  holding, and a mock cannot tell "we killed the parent" from "we killed the
  subtree" — which is exactly the pair being separated.
* **Every test is bounded by its own `wait_for`.** A first attempt at this file
  hung the runner instead of failing it. A hang and a defect must not look the
  same, so the bound is inside the test rather than around the suite.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import unittest.mock
from pathlib import Path
from typing import Any

import pytest
from agent_job_worker import agent_runner

from tests.waiting import file_text, wait_for_value, wait_until

#: Stands in for the vendor CLI: spawns a grandchild, records its pid where the
#: test can read it without depending on captured output, then hangs.
#:
#: **It handles SIGTERM and tears down its own child, and that is what makes this
#: input discriminating.** ``reaped`` sends SIGTERM first, so a cooperating child
#: gets the chance to clean up; ``proc.kill()`` sends SIGKILL, which cannot be
#: trapped, so the handler never runs and the grandchild is orphaned. A fixture
#: WITHOUT the handler leaks its grandchild under both versions — measured, and
#: it is why the first draft of this file failed against the correct code: the
#: mechanism gives the child a chance, it does not reach past it.
#:
#: That is also the real shape: `git` unlinks its lockfiles on SIGTERM (the
#: nineteen-day `shallow.lock` incident), and a vendor CLI stops its MCP servers.
#:
#: The grandchild takes DEVNULL for all three streams on purpose. Inheriting the
#: runner's pipes would make a survivor detectable as a hang instead of as a live
#: process, and this file is about the process, not the pipe.
_FAKE_CLI = """
import signal, subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(120)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
open(sys.argv[1], "w").write(str(child.pid))

def _cleanup(_signum, _frame):
    child.kill()
    sys.exit(0)

signal.signal(signal.SIGTERM, _cleanup)
time.sleep(120)
"""

#: Long enough for SIGTERM, its grace and the SIGKILL that follows; short enough
#: that a hang fails the test rather than stalling the suite.
_OUTER_BUDGET_S = 25.0

#: How long the fixture gets to fork and record its grandchild.
_GRANDCHILD_BUDGET_S = 8.0

#: How long the grandchild gets to end after the run does: the reap escalates
#: SIGTERM -> grace -> SIGKILL, and this is far past that.
_GRANDCHILD_ENDS_S = 15.0


def _is_running(pid: int) -> bool:
    """Live and not a zombie.

    `os.kill(pid, 0)` answers True for a zombie, and a zombie is the symptom in
    the severe case, so the state is read from `/proc` instead.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(") ", 1)[-1].split(" ", 1)[0] != "Z"


def _kill_if_alive(pid: int | None) -> None:
    if pid is None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


@pytest.fixture
def fake_cli(tmp_path: Path) -> tuple[Path, Path]:
    script = tmp_path / "fake_cli.py"
    script.write_text(_FAKE_CLI)
    return script, tmp_path / "grandchild.pid"


def _patched_spawn(script: Path, pid_file: Path):  # noqa: ANN202 - a local factory
    """Swap the vendor binary for the fixture, keeping the runner's own kwargs.

    `kwargs` is `Any` rather than `object` so it forwards into
    `create_subprocess_exec`'s many narrowly-typed parameters — with `object`
    pyright rejects the spread against every one of them (25 errors from one
    line, measured).
    """
    real_exec = asyncio.create_subprocess_exec

    async def _spawn(*_argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        return await real_exec(sys.executable, str(script), str(pid_file), **kwargs)

    return _spawn


async def _read_grandchild(pid_file: Path) -> int:
    """Wait for the fixture to record its grandchild, or fail saying it did not.

    Without this the test could pass over a fixture that never forked — the
    vacuous-control shape this project keeps paying for. Its budget sits inside the
    callers' own 10 s bound, so this failure, which names the cause, is the one seen.
    """
    return int(await wait_for_value(
        lambda: file_text(pid_file).strip(), bool,
        "the fixture to record its grandchild — without it the test proves nothing",
        budget_s=_GRANDCHILD_BUDGET_S,
    ))


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="reads process state from /proc")
async def test_a_timeout_takes_the_grandchild_with_it(
    fake_cli: tuple[Path, Path],
) -> None:
    """The discriminating input: a process TREE.

    Against a lone child, `proc.kill()` and a subtree reap are indistinguishable
    — which is why the old code read as correct for as long as it did.
    """
    script, pid_file = fake_cli
    grandchild: int | None = None
    try:
        with unittest.mock.patch.object(
            asyncio, "create_subprocess_exec", _patched_spawn(script, pid_file),
        ):
            run = asyncio.create_task(agent_runner._spawn_agent(  # noqa: SLF001
                claude_binary="unused", model="m", cwd=str(script.parent),
                prompt="p", timeout_seconds=1,
            ))
            grandchild = await asyncio.wait_for(_read_grandchild(pid_file), timeout=10)
            assert _is_running(grandchild), "the fixture's grandchild died on its own"
            outcome = await asyncio.wait_for(run, timeout=_OUTER_BUDGET_S)

        assert outcome.ok is False
        assert "timed out" in outcome.error

        await wait_until(
            lambda: not _is_running(grandchild),
            f"pid {grandchild} to end with the timed-out run — had it outlived the timeout, the "
            f"CLI was SIGKILLed, so its own cleanup never ran and everything underneath it was "
            f"orphaned",
            budget_s=_GRANDCHILD_ENDS_S,
        )
    finally:
        _kill_if_alive(grandchild)


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="reads process state from /proc")
async def test_cancelling_the_run_takes_the_subtree_too(
    fake_cli: tuple[Path, Path],
) -> None:
    """The incident's SECOND defect, and the one no timeout test can reach.

    `asyncio.wait_for` raises `TimeoutError` on its own deadline and
    `CancelledError` when the surrounding task is cancelled — a Temporal
    activity being cancelled is the ordinary way this happens. Handling only the
    first leaves the vendor CLI running with nobody left to stop it.
    """
    script, pid_file = fake_cli
    grandchild: int | None = None
    try:
        with unittest.mock.patch.object(
            asyncio, "create_subprocess_exec", _patched_spawn(script, pid_file),
        ):
            run = asyncio.create_task(agent_runner._spawn_agent(  # noqa: SLF001
                claude_binary="unused", model="m", cwd=str(script.parent),
                prompt="p", timeout_seconds=120,   # far beyond the cancellation
            ))
            grandchild = await asyncio.wait_for(_read_grandchild(pid_file), timeout=10)
            run.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(run, timeout=_OUTER_BUDGET_S)

        await wait_until(
            lambda: not _is_running(grandchild),
            f"pid {grandchild} to end with the cancelled run — had it survived cancellation, only "
            f"the timeout path stops the CLI, and a cancelled activity leaks a live process",
            budget_s=_GRANDCHILD_ENDS_S,
        )
    finally:
        _kill_if_alive(grandchild)
