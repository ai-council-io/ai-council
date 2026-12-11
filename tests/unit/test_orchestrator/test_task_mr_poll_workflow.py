"""Tests for ``TaskMrPollSweepWorkflow`` (T1.9.b, ADR-024).

Pattern mirrors ``test_project_main_poll_workflow.py``:

* Activity bodies captured into module-level dicts so the test harness
  can observe what the sweep did without touching the Temporal sandbox.
* A fake ``TaskLifecycleWorkflow`` registered under the real name lets
  ``get_external_workflow_handle(...).signal("mr_merged")`` resolve to
  a pre-started workflow that exposes a ``was_signalled()`` query.  We
  seed one started lifecycle workflow per task that should receive a
  signal.

What the tests verify
---------------------

* Empty list is a no-op (no writes, no signals).
* ``open → merged`` transition both signals the lifecycle AND writes
  the new state.
* ``open → closed`` transition writes the new state but does NOT
  signal (lifecycle semantics: only merge flips to completed).
* No-change poll only stamps ``mr_last_polled_at``.
* Forge outage (poll result has non-empty ``error``) skips the write.
* Deletion-race (set_task_mr returns False) is logged but not counted
  as a failure.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.task_mr_poll import (
    RepoMrToPoll,
    SubmittedTaskToPoll,
    TaskMrPollResult,
)
from orchestrator_service.workflows.task_mr_poll import (
    TaskMrPollSweepInput,
    TaskMrPollSweepOutput,
    TaskMrPollSweepWorkflow,
)
from temporalio import activity, workflow
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-task-mr-poll"


# ---------------------------------------------------------------------------
# Capture-style fakes for each activity.
# ---------------------------------------------------------------------------


_list_result: list[SubmittedTaskToPoll] = []
_poll_map: dict[str | tuple[str, str], TaskMrPollResult] = {}
_set_calls: list[tuple[str, str, int, str]] = []
_set_updated: dict[str, bool] = {}


@activity.defn(name="list_submitted_tasks_for_poll")
async def fake_list() -> list[SubmittedTaskToPoll]:
    return list(_list_result)


@activity.defn(name="poll_task_mr_state")
async def fake_poll(task: SubmittedTaskToPoll) -> TaskMrPollResult:
    # Multi-repo sweeps poll several MRs under one task_id — the
    # (task_id, mr_provider_id) key wins when present.
    keyed = _poll_map.get((task.task_id, task.mr_provider_id))
    if keyed is not None:
        return keyed
    return _poll_map.get(
        task.task_id,
        TaskMrPollResult(task_id=task.task_id, previous_state=task.mr_state),
    )


@activity.defn(name="set_task_mr_after_poll")
async def fake_set_task_mr(
    task_id: str,
    new_state: str,
    polled_at_unix_seconds: int,
    repo_name: str = "",
) -> bool:
    _set_calls.append((task_id, new_state, polled_at_unix_seconds, repo_name))
    return _set_updated.get(task_id, True)


# Fake TaskLifecycleWorkflow — receives the ``mr_merged`` signal and
# stores a boolean we can query from the test after the sweep completes.
# Registered under the real workflow's name so
# ``get_external_workflow_handle(...).signal("mr_merged")`` resolves.


@workflow.defn(name="TaskLifecycleWorkflow")
class FakeTaskLifecycleWorkflow:
    """Minimal stand-in that acknowledges ``mr_merged`` + terminates.

    The sweep under test signals this workflow; the real
    ``TaskLifecycleWorkflow.mr_merged`` sets a sticky flag and advances
    its state machine. For the sweep-level assertion we only need the
    signal delivery to succeed (the sweep's counter increments after
    ``await handle.signal`` resolves), so the fake simply returns when
    the signal arrives.
    """

    def __init__(self) -> None:
        self._mr_merged = False

    @workflow.run
    async def run(self, _placeholder: str = "") -> str:
        await workflow.wait_condition(lambda: self._mr_merged)
        return "merged"

    @workflow.signal
    def mr_merged(self) -> None:
        self._mr_merged = True


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _list_result.clear()
    _poll_map.clear()
    _set_calls.clear()
    _set_updated.clear()


async def _run_sweep(
    env: WorkflowEnvironment,
    started_lifecycles: list[str] | None = None,
) -> TaskMrPollSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskMrPollSweepWorkflow, FakeTaskLifecycleWorkflow],
        activities=[fake_list, fake_poll, fake_set_task_mr],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        # Pre-start any lifecycle workflows the sweep should target.  We
        # pass the SAME untyped argument the real workflow expects; the
        # fake ignores it.
        for task_id in started_lifecycles or []:
            await env.client.start_workflow(
                FakeTaskLifecycleWorkflow.run,
                "",
                id=f"task-lifecycle-{task_id}",
                task_queue=QUEUE,
            )

        return await env.client.execute_workflow(
            TaskMrPollSweepWorkflow.run,
            TaskMrPollSweepInput(),
            id="test-task-mr-poll-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _task(
    task_id: str, state: str = "open",
) -> SubmittedTaskToPoll:
    return SubmittedTaskToPoll(
        task_id=task_id,
        user_id="u-1",
        provider="gitlab",
        provider_repo_id="acme/alpha",
        mr_provider_id="42",
        mr_state=state,
    )


@pytest.mark.asyncio
class TestEmptySweep:
    async def test_noop_when_no_tasks(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env)
        assert out.tasks_considered == 0
        assert out.tasks_polled == 0
        assert out.state_transitions == 0
        assert out.mr_merged_signals_sent == 0
        assert _set_calls == []


@pytest.mark.asyncio
class TestMergeTransition:
    async def test_open_to_merged_signals_and_writes(self) -> None:
        _list_result.append(_task("t-merge", state="open"))
        _poll_map["t-merge"] = TaskMrPollResult(
            task_id="t-merge",
            previous_state="open",
            new_state="merged",
            state_changed=True,
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env, started_lifecycles=["t-merge"])
        assert out.tasks_polled == 1
        assert out.state_transitions == 1
        # Counter increments only after ``await handle.signal(...)``
        # resolves, proving the signal was accepted by Temporal for the
        # lifecycle workflow. The fake workflow's own signal handler
        # flipping the internal flag is irrelevant at sweep level.
        assert out.mr_merged_signals_sent == 1
        # Sweep writes merged state + timestamp.
        assert len(_set_calls) == 1
        task_id, new_state, ts, _repo = _set_calls[0]
        assert task_id == "t-merge"
        assert new_state == "merged"
        assert ts > 0


@pytest.mark.asyncio
class TestClosedTransition:
    async def test_open_to_closed_writes_but_does_not_signal(self) -> None:
        _list_result.append(_task("t-closed", state="open"))
        _poll_map["t-closed"] = TaskMrPollResult(
            task_id="t-closed",
            previous_state="open",
            new_state="closed",
            state_changed=True,
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            # No lifecycle workflow pre-started — the sweep must not try
            # to signal, so this should succeed without failing on a
            # missing target.
            out = await _run_sweep(env)
        assert out.state_transitions == 1
        assert out.mr_merged_signals_sent == 0
        assert _set_calls == [("t-closed", "closed", _set_calls[0][2], "")]


@pytest.mark.asyncio
class TestNoChangePoll:
    async def test_unchanged_state_only_stamps_timestamp(self) -> None:
        _list_result.append(_task("t-quiet", state="open"))
        _poll_map["t-quiet"] = TaskMrPollResult(
            task_id="t-quiet",
            previous_state="open",
            new_state="open",
            state_changed=False,
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env)
        assert out.tasks_polled == 1
        assert out.state_transitions == 0
        assert out.mr_merged_signals_sent == 0
        # Empty state means "leave unchanged" — only the timestamp is
        # written.
        assert len(_set_calls) == 1
        task_id, new_state, _ts, _repo = _set_calls[0]
        assert task_id == "t-quiet"
        assert new_state == ""


@pytest.mark.asyncio
class TestForgeOutage:
    async def test_error_result_skips_write(self) -> None:
        _list_result.append(_task("t-down", state="open"))
        _poll_map["t-down"] = TaskMrPollResult(
            task_id="t-down",
            previous_state="open",
            new_state="",
            state_changed=False,
            error="forge 503",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env)
        # tasks_polled counter increments only on a clean read; a forge
        # failure does NOT count as polled.
        assert out.tasks_polled == 0
        # No write — avoids pretending we have a fresh read.
        assert _set_calls == []


@pytest.mark.asyncio
class TestDeletionRace:
    async def test_set_task_mr_false_is_not_a_failure(self) -> None:
        _list_result.append(_task("t-gone", state="open"))
        _poll_map["t-gone"] = TaskMrPollResult(
            task_id="t-gone",
            previous_state="open",
            new_state="merged",
            state_changed=True,
        )
        _set_updated["t-gone"] = False

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env, started_lifecycles=["t-gone"])

        # Signal still fires — by design, we signal before writing so the
        # mid-sweep delete doesn't lose the notification.
        assert out.mr_merged_signals_sent == 1
        # Write attempted but row missing — not a failure.
        assert out.state_writes_succeeded == 0
        assert out.failed_task_ids == []


@pytest.mark.asyncio
class TestSweepDrains:
    async def test_one_failed_task_does_not_stop_others(self) -> None:
        _list_result.extend(
            [
                _task("t-fail", state="open"),
                _task("t-ok", state="open"),
            ],
        )
        _poll_map["t-ok"] = TaskMrPollResult(
            task_id="t-ok",
            previous_state="open",
            new_state="closed",
            state_changed=True,
        )
        # t-fail: poll result says state changed, but set_task_mr raises.
        # To trigger the sweep-level catch we have the fake raise.
        _poll_map["t-fail"] = TaskMrPollResult(
            task_id="t-fail",
            previous_state="open",
            new_state="closed",
            state_changed=True,
        )

        failing_ids = {"t-fail"}

        @activity.defn(name="set_task_mr_after_poll")
        async def failing_set_task_mr(
            task_id: str, new_state: str, polled_at_unix_seconds: int,
            repo_name: str = "",
        ) -> bool:
            if task_id in failing_ids:
                raise RuntimeError("state down for this one")
            _set_calls.append(
                (task_id, new_state, polled_at_unix_seconds, repo_name))
            return _set_updated.get(task_id, True)

        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[TaskMrPollSweepWorkflow, FakeTaskLifecycleWorkflow],
                activities=[fake_list, fake_poll, failing_set_task_mr],
            )
            runner = asyncio.create_task(_worker_run(worker))
            try:
                out = await env.client.execute_workflow(
                    TaskMrPollSweepWorkflow.run,
                    TaskMrPollSweepInput(),
                    id="test-task-mr-poll-sweep-drains",
                    task_queue=QUEUE,
                )
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)

        assert out.tasks_considered == 2
        # t-ok processed end-to-end.
        assert ("t-ok", "closed", _set_calls[-1][2], "") in _set_calls
        # t-fail recorded as failed but didn't poison the sweep.
        assert "t-fail" in out.failed_task_ids


@pytest.mark.asyncio
class TestMultiRepoMrSweep:
    """ADR-046 (M5.4.b): per-repo MR set — poll all, complete when ALL merged."""

    @staticmethod
    def _task(mrs: list[RepoMrToPoll]) -> SubmittedTaskToPoll:
        return SubmittedTaskToPoll(
            task_id="t-multi", user_id="u-1",
            provider="gitlab", provider_repo_id="101",
            mr_provider_id="7", mr_state="open",
            repo_mrs=mrs,
        )

    async def test_partial_merge_does_not_signal(self) -> None:
        _list_result.append(self._task([
            RepoMrToPoll("api", "gitlab", "101", "7", "open"),
            RepoMrToPoll("web", "gitlab", "102", "9", "open"),
        ]))
        _poll_map[("t-multi", "7")] = TaskMrPollResult(
            task_id="t-multi", previous_state="open",
            new_state="merged", state_changed=True,
        )
        _poll_map[("t-multi", "9")] = TaskMrPollResult(
            task_id="t-multi", previous_state="open",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env, started_lifecycles=["t-multi"])
        assert out.mr_merged_signals_sent == 0
        assert out.state_transitions == 1
        # Per-repo write carried the repo name.
        assert ("t-multi", "merged", _set_calls[0][2], "api") in _set_calls

    async def test_all_merged_signals_lifecycle(self) -> None:
        _list_result.append(self._task([
            RepoMrToPoll("api", "gitlab", "101", "7", "merged"),
            RepoMrToPoll("web", "gitlab", "102", "9", "open"),
        ]))
        # api already merged (no change); web flips to merged this sweep.
        _poll_map[("t-multi", "7")] = TaskMrPollResult(
            task_id="t-multi", previous_state="merged",
        )
        _poll_map[("t-multi", "9")] = TaskMrPollResult(
            task_id="t-multi", previous_state="open",
            new_state="merged", state_changed=True,
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env, started_lifecycles=["t-multi"])
        assert out.mr_merged_signals_sent == 1

    async def test_forge_outage_on_one_mr_keeps_polling_others(self) -> None:
        _list_result.append(self._task([
            RepoMrToPoll("api", "gitlab", "101", "7", "open"),
            RepoMrToPoll("web", "gitlab", "102", "9", "open"),
        ]))
        _poll_map[("t-multi", "7")] = TaskMrPollResult(
            task_id="t-multi", previous_state="open", error="503",
        )
        _poll_map[("t-multi", "9")] = TaskMrPollResult(
            task_id="t-multi", previous_state="open",
            new_state="merged", state_changed=True,
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run_sweep(env, started_lifecycles=["t-multi"])
        # web polled + written; api untouched; no completion signal
        # (api's observed state stays "open").
        assert out.mr_merged_signals_sent == 0
        repos_written = [c[3] for c in _set_calls]
        assert repos_written == ["web"]
