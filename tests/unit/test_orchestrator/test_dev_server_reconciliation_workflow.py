"""Tests for ``DevServerReconciliationSweepWorkflow`` (T10.4.c.2.b).

Uses ``WorkflowEnvironment.start_time_skipping`` per the existing
codebase pattern (cf. ``test_project_main_poll_workflow.py``).  Real
activities are replaced with capture-style fakes so the test
observes the sweep's branching logic without any real gRPC.  The
per-row reconciliation outcome (state_changed True/False/raise) is
controlled by ``_reconcile_outcomes`` keyed on task_id.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.dev_server import (
    ReconcileDevServerResult,
    RunningDevServer,
)
from orchestrator_service.workflows.dev_server_reconciliation import (
    DevServerReconciliationSweepInput,
    DevServerReconciliationSweepOutput,
    DevServerReconciliationSweepWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-dev-server-reconciliation"


# ---------------------------------------------------------------------------
# Capture-style fakes registered under the real activities' names so the
# workflow's ``execute_activity`` calls resolve to them.
# ---------------------------------------------------------------------------


_list_result: list[RunningDevServer] = []
# task_id → outcome.  An outcome can be a ``ReconcileDevServerResult``
# (success path) or a ``BaseException`` instance (per-row failure
# path) — the fake re-raises the latter to exercise the workflow's
# swallow-and-continue behaviour.
_reconcile_outcomes: dict[
    str, ReconcileDevServerResult | BaseException
] = {}
_reconcile_calls: list[tuple[str, str]] = []


@activity.defn(name="list_running_dev_servers")
async def fake_list_running() -> list[RunningDevServer]:
    return list(_list_result)


@activity.defn(name="reconcile_dev_server")
async def fake_reconcile(
    task_id: str, vm_id: str,
) -> ReconcileDevServerResult:
    _reconcile_calls.append((task_id, vm_id))
    outcome = _reconcile_outcomes.get(task_id)
    if outcome is None:
        # Default: healthy no-op.  Tests that want a different shape
        # populate _reconcile_outcomes explicitly.
        return ReconcileDevServerResult(
            task_id=task_id, agent_status="RUNNING",
            state_status_before="running", state_status_after="running",
            state_changed=False,
        )
    if isinstance(outcome, BaseException):
        raise outcome
    return outcome


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _list_result.clear()
    _reconcile_outcomes.clear()
    _reconcile_calls.clear()


async def _run(env: WorkflowEnvironment) -> DevServerReconciliationSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[DevServerReconciliationSweepWorkflow],
        activities=[fake_list_running, fake_reconcile],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            DevServerReconciliationSweepWorkflow.run,
            DevServerReconciliationSweepInput(),
            id="test-dev-server-reconciliation-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _row(task_id: str, vm_id: str = "vm-1") -> RunningDevServer:
    return RunningDevServer(task_id=task_id, vm_id=vm_id)


def _reconciled(
    task_id: str, before: str = "running", after: str = "crashed",
) -> ReconcileDevServerResult:
    return ReconcileDevServerResult(
        task_id=task_id, agent_status="NOT_FOUND",
        state_status_before=before, state_status_after=after,
        state_changed=True,
    )


def _healthy(task_id: str) -> ReconcileDevServerResult:
    return ReconcileDevServerResult(
        task_id=task_id, agent_status="RUNNING",
        state_status_before="running", state_status_after="running",
        state_changed=False,
    )


# ---------------------------------------------------------------------------
# Empty / single-row baselines
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestEmptySweep:
    async def test_no_rows_means_no_activity_calls(self) -> None:
        """Sweep on an empty state-side dev_server table → no per-row
        reconcile dispatched, counters all zero."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.examined_count == 0
        assert out.reconciled_count == 0
        assert out.failed_count == 0
        assert out.failed_task_ids == []
        assert _reconcile_calls == []


@pytest.mark.asyncio
class TestSingleRow:
    async def test_healthy_row_counted_examined_not_reconciled(self) -> None:
        """Agent says RUNNING (matches state) → examined++, NOT reconciled.
        Workflow uses ``state_changed`` to gate reconciliation counting,
        not just "activity was called"."""
        _list_result.append(_row("t-1"))
        _reconcile_outcomes["t-1"] = _healthy("t-1")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.examined_count == 1
        assert out.reconciled_count == 0
        assert out.failed_count == 0
        # Per-row activity still fired (we don't pre-filter healthy
        # rows on the workflow side — the activity is the source of
        # truth for "did agent disagree with state").
        assert _reconcile_calls == [("t-1", "vm-1")]

    async def test_changed_row_counted_examined_and_reconciled(self) -> None:
        """Agent says NOT_FOUND → state.crashed → reconciled++."""
        _list_result.append(_row("t-1"))
        _reconcile_outcomes["t-1"] = _reconciled("t-1")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.examined_count == 1
        assert out.reconciled_count == 1
        assert out.failed_count == 0
        assert out.failed_task_ids == []


# ---------------------------------------------------------------------------
# Mixed batches + per-row failure swallow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestMixedBatch:
    async def test_three_rows_mixed_outcomes(self) -> None:
        """3 examined, 1 reconciled (changed), 1 healthy (no-op), 1 failed
        (activity raised) — counters add up, failed task_id surfaced."""
        _list_result.extend([
            _row("t-healthy"),
            _row("t-changed"),
            _row("t-broken"),
        ])
        _reconcile_outcomes["t-healthy"] = _healthy("t-healthy")
        _reconcile_outcomes["t-changed"] = _reconciled("t-changed")
        _reconcile_outcomes["t-broken"] = RuntimeError("simulated failure")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.examined_count == 3
        assert out.reconciled_count == 1
        assert out.failed_count == 1
        assert out.failed_task_ids == ["t-broken"]
        # All three rows were attempted — the failure on t-broken did
        # NOT short-circuit the sweep before t-changed.  Workflow
        # ordering is the iteration order of the activity's returned
        # list, so verify all three appear in _reconcile_calls.
        called_task_ids = {tid for (tid, _vm) in _reconcile_calls}
        assert called_task_ids == {"t-healthy", "t-changed", "t-broken"}

    async def test_per_row_failure_does_not_poison_subsequent_rows(
        self,
    ) -> None:
        """Even when the FIRST row raises, the sweep continues to the rest.
        Pinning this prevents a future refactor from accidentally
        re-raising the first failure and dropping all subsequent rows."""
        _list_result.extend([
            _row("t-first-fails"),
            _row("t-second-ok"),
            _row("t-third-ok"),
        ])
        _reconcile_outcomes["t-first-fails"] = RuntimeError("boom")
        _reconcile_outcomes["t-second-ok"] = _reconciled("t-second-ok")
        _reconcile_outcomes["t-third-ok"] = _reconciled("t-third-ok")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.examined_count == 3
        assert out.reconciled_count == 2
        assert out.failed_count == 1
        assert out.failed_task_ids == ["t-first-fails"]


# ---------------------------------------------------------------------------
# Failed-task-id list cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFailedTaskIdsCap:
    async def test_failed_list_capped_at_max(self) -> None:
        """Defence-in-depth: a pathological sweep with hundreds of
        failures must not bloat Temporal history with a giant
        failed_task_ids list.  Workflow caps at 20."""
        # 30 failing rows.  The cap should kick in at 20.
        for i in range(30):
            _list_result.append(_row(f"t-{i}"))
            _reconcile_outcomes[f"t-{i}"] = RuntimeError("fail")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.examined_count == 30  # noqa: PLR2004
        # failed_count tracks how many entries got added — which equals
        # the cap once the cap kicks in.  The total *attempted* row
        # count is examined_count.
        assert out.failed_count == 20  # noqa: PLR2004
        assert len(out.failed_task_ids) == 20  # noqa: PLR2004
        # The first 20 task_ids are the ones that made it in (insertion
        # order).  Later failures are silently dropped from the surface
        # list — they're still failures, but the operator doesn't get a
        # specific id for them.
        assert out.failed_task_ids == [f"t-{i}" for i in range(20)]
