"""A host job the Temporal server has given up on stops its CLI, and says so in one line.

2026-10-22/23, the dev stand: the host slept from 22:20 to 08:48 with four knowledge-review runs in
flight. On waking, the server — counting ``start_to_close`` on the wall clock — timed every one of
them out at once (``ActivityTaskTimedOut`` 05:48:58Z) and their workflows removed the checkouts. The
worker — counting on the monotonic clock, which a suspend does not advance — never learned of it: no
host activity heartbeated, so nothing could carry the server's answer back. It let ``claude`` finish,
asked a correction in a checkout that was gone, logged a ``FileNotFoundError`` traceback, and spent
six model calls (~$1.9) whose answers the server threw away ("Activity not found on completion").

Two halves, both driven here through a REAL Temporal test server and a REAL child process (the real
``agent_runner._spawn_agent`` runs a fake CLI): ``HeartbeatInterceptor`` makes every host activity
heartbeat, so the server's "I no longer hold this" arrives as a cancellation that ``reaped`` turns
into a SIGTERM for the CLI; and that cancellation — which temporalio would log as "Completing
activity as failed" WITH a traceback, because it is not a cancellation by request — leaves as ONE
line naming the cause.

The second test is the control: the same job on a worker without the interceptor must still be
running its CLI after the server gave up. If it were not, the first test would pass for a reason
that is not the interceptor.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import signal
import stat
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.heartbeat import HeartbeatInterceptor
from temporalio import activity, workflow
from temporalio.client import WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Interceptor, UnsandboxedWorkflowRunner, Worker

from tests.waiting import file_text, wait_for_value

QUEUE = "heartbeat-test"

#: The activity's ``start_to_close``. Long on purpose: the worker's OWN timer (sdk-core counts it on
#: the monotonic clock and cancels a job it sees expire — reason TIMED_OUT) must not fire inside the
#: test, because on the night that fixed this it did not either: a suspend does not advance the
#: monotonic clock. The server giving up is stood in for by terminating the workflow: both leave the
#: server holding no such attempt, and that — answered to a heartbeat as NotFound — is all the
#: worker can learn. (A time-skipped timeout could not be driven: the test server's skip waits on a
#: running activity and the RPC expires.)
_START_TO_CLOSE_S = 60.0
#: How often the worker may tell the server it is alive. Seconds in production; a fraction here so
#: the server's answer arrives inside the test's budget.
_THROTTLE_S = 0.2
#: How long the CLI would run if nobody stopped it — far past anything the test waits for.
_CLI_RUNS_S = 60
#: The time the worker gets, after the server gave up, to stop its CLI.
_STOP_BUDGET_S = 8.0
#: How long the terminated workflow may take to answer. A terminate answers at once; the bound is
#: here because a workflow task that cannot activate is retried forever, and this directory has no
#: conftest ceiling to turn that into a failure (tests/unit/test_shared/
#: test_a_workflow_test_runs_under_a_ceiling.py).
_RESULT_BUDGET_S = 30.0

#: Stands in for ``claude``: records its pid, then says which signal ended it.
_FAKE_CLI = f"""#!{sys.executable}
import os, signal, sys, time
said = os.environ["FAKE_CLI_SAID"]

def _ended_by(signum, _frame):
    open(said, "w").write(signal.Signals(signum).name)
    sys.exit(0)

signal.signal(signal.SIGTERM, _ended_by)
signal.signal(signal.SIGINT, _ended_by)
open(os.environ["FAKE_CLI_PID"], "w").write(str(os.getpid()))
time.sleep({_CLI_RUNS_S})
"""


@activity.defn(name="heartbeat_test_job")
async def a_host_job(cli: str, cwd: str) -> str:
    """A host job's one long wait: the real runner spawning the CLI and waiting on it."""
    outcome = await agent_runner._spawn_agent(  # noqa: SLF001 — the spawn is the subject
        claude_binary=cli, model="m", cwd=cwd, prompt="p", timeout_seconds=_CLI_RUNS_S * 2,
    )
    return outcome.error


@workflow.defn(name="HeartbeatTestWorkflow")
class HeartbeatTestWorkflow:
    @workflow.run
    async def run(self, cli: str, cwd: str) -> str:
        return await workflow.execute_activity(
            a_host_job,
            args=[cli, cwd],
            start_to_close_timeout=timedelta(seconds=_START_TO_CLOSE_S),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    cli = tmp_path / "claude"
    cli.write_text(_FAKE_CLI)
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    pid_file, said = tmp_path / "cli.pid", tmp_path / "said"
    monkeypatch.setenv("FAKE_CLI_PID", str(pid_file))
    monkeypatch.setenv("FAKE_CLI_SAID", str(said))
    return cli, pid_file, said


def _text(path: Path) -> str:
    return file_text(path).strip()


async def _the_signal_that_ended_it(said: Path) -> str:
    """The arm with the interceptor: the CLI must be stopped inside the worker's budget."""
    return await wait_for_value(
        lambda: _text(said), bool,
        "the worker to stop its CLI after the server gave up — otherwise the job spends the model "
        "on an answer nobody can take",
        budget_s=_STOP_BUDGET_S,
    )


async def _what_it_said_by_the_end_of_the_budget(said: Path) -> str:
    """The control: the worker's whole budget passes, and nothing arriving can end it early."""
    await asyncio.sleep(_STOP_BUDGET_S)
    return _text(said)


def _alive(pid: int) -> bool:
    # A zombie answers os.kill(pid, 0) — read the state instead. A process reaped between the open
    # and the read answers ESRCH (ProcessLookupError), not ENOENT: it is gone all the same.
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return False
    return state != "Z"


async def _gave_up_on(
    interceptors: list[Interceptor], cli: Path, cwd: Path, pid_file: Path, said: Path,
    observe: Callable[[Path], Awaitable[str]],
) -> tuple[int, str, float, bool]:
    """Start the job, let the server give it up while the worker's own clock has not moved, and
    then, with the worker STILL running, give the worker its budget to stop the CLI — read by
    *observe*. Returns the CLI's pid, the signal that ended it ("" when it is still running), how
    long after the server gave up that answer came, and whether the CLI was alive at the end — read
    while the worker still runs, since stopping the worker stops its jobs anyway."""
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[HeartbeatTestWorkflow],
            activities=[a_host_job],
            interceptors=interceptors,
            workflow_runner=UnsandboxedWorkflowRunner(),
            default_heartbeat_throttle_interval=timedelta(seconds=_THROTTLE_S),
            max_heartbeat_throttle_interval=timedelta(seconds=_THROTTLE_S),
        )
        async with worker:
            handle = await env.client.start_workflow(
                HeartbeatTestWorkflow.run,
                args=[str(cli), str(cwd)],
                id=f"heartbeat-{uuid.uuid4()}",
                task_queue=QUEUE,
            )
            pid = int(await wait_for_value(
                lambda: _text(pid_file), bool,
                "the fake CLI to start — without it the test proves nothing",
                budget_s=_STOP_BUDGET_S,
            ))
            await handle.terminate(reason="the server gave the job up while its host slept")
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=_RESULT_BUDGET_S)
            gave_up = time.monotonic()
            ended_by = await observe(said)
            return pid, ended_by, time.monotonic() - gave_up, _alive(pid)


def _kill(pid: int) -> None:
    if pid:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.asyncio
async def test_the_worker_stops_its_cli_once_the_server_gave_up(
    fake_cli: tuple[Path, Path, Path], tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    cli, pid_file, said = fake_cli
    caplog.set_level(logging.DEBUG)
    pid = 0
    try:
        pid, ended_by, after, _ = await _gave_up_on(
            [HeartbeatInterceptor(every=_THROTTLE_S)], cli, tmp_path, pid_file, said,
            _the_signal_that_ended_it,
        )
        assert ended_by == "SIGTERM", (
            f"the CLI was not stopped within {_STOP_BUDGET_S}s of the server giving up "
            f"(ended by: {ended_by or 'nothing'}) — the job would spend the model on an answer "
            f"nobody can take"
        )
        assert after < _STOP_BUDGET_S
    finally:
        _kill(pid)

    said_why = [
        r for r in caplog.records
        if r.name.startswith("agent_job_worker") and "no longer holds" in r.getMessage()
    ]
    assert said_why, "the worker stopped the job without saying why"
    assert all(r.levelno == logging.WARNING and not r.exc_info for r in said_why)
    tracebacks = [
        f"{r.name}: {r.getMessage()}" for r in caplog.records
        if r.levelno >= logging.WARNING and r.exc_info
    ]
    assert not tracebacks, f"a job the server gave up on still logs a traceback: {tracebacks}"


@pytest.mark.asyncio
async def test_the_worker_the_host_runs_carries_the_interceptor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests above prove the interceptor; this proves the worker the host actually starts has
    it, and lets the SDK send a heartbeat as often as the interceptor makes one — read off the real
    ``build_worker``, not restated."""
    from agent_job_worker import main
    from agent_job_worker.extension import AgentJobWorkerExtension
    from agent_job_worker.heartbeat import BEAT_EVERY_S

    built: dict[str, object] = {}

    def _record(_client: object, **kwargs: object) -> object:
        built.update(kwargs)
        return object()

    monkeypatch.setattr(main, "Worker", _record)
    await main.build_worker(object(), AgentJobWorkerExtension())  # type: ignore[arg-type] — the recorder takes any client

    interceptors = built.get("interceptors") or []
    assert any(isinstance(i, HeartbeatInterceptor) for i in interceptors), (  # type: ignore[union-attr]
        "the host's worker runs its jobs without heartbeats — a job the server gave up on keeps "
        "spending the model"
    )
    assert built.get("default_heartbeat_throttle_interval") == timedelta(seconds=BEAT_EVERY_S)


@pytest.mark.asyncio
async def test_without_the_interceptor_the_cli_outlives_the_server_s_answer(
    fake_cli: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    """The control: no heartbeat, so the server's answer has no way back — the CLI is still running
    when the worker's budget to stop it is over. This is the night of 2026-10-22."""
    cli, pid_file, said = fake_cli
    pid = 0
    try:
        pid, ended_by, _, alive = await _gave_up_on(
            [], cli, tmp_path, pid_file, said, _what_it_said_by_the_end_of_the_budget,
        )
        assert ended_by == "", f"the CLI was ended by {ended_by} without the interceptor"
        assert alive, "the CLI is gone, yet nothing stopped it — the control measures nothing"
    finally:
        _kill(pid)


def test_a_cli_reaped_while_its_state_is_read_is_not_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stopped CLI may be reaped between ``/proc/<pid>/stat`` being opened and read; the kernel
    then answers ESRCH, not ENOENT. That is the outcome the first test wants, and the instrument
    must read it as "gone", not fail the test with it."""

    def _reaped_mid_read(_path: Path, *_args: object, **_kwargs: object) -> str:
        raise ProcessLookupError(errno.ESRCH, os.strerror(errno.ESRCH))

    monkeypatch.setattr(Path, "read_text", _reaped_mid_read)

    assert _alive(os.getpid()) is False
