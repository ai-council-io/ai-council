"""Ctrl+C in the worker's terminal stops the WORKER; the vendor CLI it runs is stopped by the worker.

A terminal delivers Ctrl+C as SIGINT to its whole foreground process GROUP. A child spawned into the
worker's group gets that signal straight from the terminal, at the same instant as the worker, and
dies before the worker has begun its own shutdown. The runner then reads an ordinary exit by signal —
"claude exited -2 before the model said anything" — and every task of the job is recorded as a
failure of the job, an attempt spent. Measured 2026-10-13 18:34 local: one Ctrl+C on the host worker
spent an attempt on 12 knowledge-review requests.

The worker's own stop is a different fact: it cancels the activity, `reaped` stops the CLI, and
Temporal reports the job as cut by the worker's shutdown — which the orchestrator reads as "did not
run" and waits on without spending an attempt (`out_of_band.is_worker_shutdown`).

So the test signals a GROUP, as the terminal does, and asks the CLI which signal ended it: SIGTERM is
the worker's reap, SIGINT is the terminal reaching past the worker. A real process tree and real
signals — the question is what the OS delivers, which no mock can answer.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests.waiting import file_text, wait_for_value_blocking

#: Stands in for the vendor CLI: records its pid, then says which signal ended it.
_FAKE_CLI = """
import os, signal, sys, time
said = sys.argv[2]

def _ended_by(signum, _frame):
    open(said, "w").write(signal.Signals(signum).name)
    sys.exit(0)

signal.signal(signal.SIGINT, _ended_by)
signal.signal(signal.SIGTERM, _ended_by)
open(sys.argv[1], "w").write(str(os.getpid()))
time.sleep(60)
"""

#: Stands in for the worker: runs the real `_spawn_agent` with the CLI swapped for the fixture, under
#: `asyncio.run`, whose own SIGINT handling cancels the run — the worker's stop path in miniature
#: (the real worker turns SIGINT into a Temporal shutdown, which cancels the activity the same way).
_WORKER = """
import asyncio, sys
from agent_job_worker import agent_runner

cli, pid_file, said = sys.argv[1:4]
real_exec = asyncio.create_subprocess_exec

async def _spawn(*_argv, **kwargs):
    return await real_exec(sys.executable, cli, pid_file, said, **kwargs)

asyncio.create_subprocess_exec = _spawn

async def main():
    await agent_runner._spawn_agent(
        claude_binary="unused", model="m", cwd=".", prompt="p", timeout_seconds=60,
    )

try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
"""

_BUDGET_S = 20.0


def _written(path: Path, what: str) -> str:
    """What the fixture wrote to *path*, once it has written anything."""
    return wait_for_value_blocking(lambda: file_text(path).strip(), bool, what, budget_s=_BUDGET_S)


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are a POSIX notion")
def test_ctrl_c_in_the_worker_s_terminal_reaches_the_worker_not_its_cli(tmp_path: Path) -> None:
    cli = tmp_path / "fake_cli.py"
    cli.write_text(_FAKE_CLI)
    worker = tmp_path / "worker.py"
    worker.write_text(_WORKER)
    pid_file, said = tmp_path / "cli.pid", tmp_path / "said"

    # The worker leads a group of its own, as a shell gives a foreground job one — so the group
    # signal below reaches the worker and whatever shares its group, and never this test runner.
    proc = subprocess.Popen(  # noqa: S603 — our own interpreter running our own fixture
        [sys.executable, str(worker), str(cli), str(pid_file), str(said)],
        start_new_session=True, cwd=tmp_path,
    )
    cli_pid = 0
    try:
        cli_pid = int(_written(pid_file, "the fixture CLI to start — without it the test proves nothing"))

        os.killpg(proc.pid, signal.SIGINT)   # what the terminal does on Ctrl+C
        proc.wait(timeout=_BUDGET_S)

        ended_by = _written(said, "the CLI to say which signal ended it")
        assert ended_by == "SIGTERM", (
            f"the CLI was ended by {ended_by or 'nothing it could name'}: the terminal's Ctrl+C "
            f"reached it past the worker, so the job reads as one that failed rather than one its "
            f"worker stopped — the CLI must run in a session of its own"
        )
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        if cli_pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(cli_pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
