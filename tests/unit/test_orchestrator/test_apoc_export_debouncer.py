"""Tests for ApocExportDebouncerWorkflow (P0.3.e / ADR-023).

Uses Temporal's time-skipping environment so the 30 s debounce windows
and continue-as-new rotation exercise in real time but without wall
clock waits. The backup activity is stubbed to assert when it fires, with what, and
reset-on-new-signal behaviour; what one fire does is
``test_export_bundle.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest
from ai_council_shared.workflows import ApocExportDebouncerInput
from orchestrator_service.activities.export_bundle import ExportedBundle
from orchestrator_service.activities.upload_export import UploadResult
from orchestrator_service.workflows.apoc_export_debouncer import (
    ApocExportDebouncerWorkflow,
)
from temporalio import activity
from temporalio.client import WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-apoc-export-debouncer"


# ---------------------------------------------------------------------------
# Mutable module-level test state (reset per test via fixture)
# ---------------------------------------------------------------------------


@dataclass
class _CallRecord:
    activity: str
    args: tuple[Any, ...]


_calls: list[_CallRecord] = []
# Whether the project has anything to back up; tests flip it.
_empty = False


@activity.defn(name="export_project_bundle")
async def mock_export_project_bundle(
    project_id: str, exported_at: datetime, exporter_version: str,
) -> ExportedBundle:
    _calls.append(_CallRecord("export_bundle", (project_id, exported_at, exporter_version)))
    if _empty:
        return ExportedBundle(conventions=0, knowledge_entries=0)
    return ExportedBundle(
        conventions=1, knowledge_entries=0,
        upload=UploadResult(
            object_key=f"conventions-knowledge/{project_id}/x.json", bucket="test-bucket",
            etag='"x"', version_id="v1", size_bytes=24,
        ),
    )


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    global _empty
    _calls.clear()
    _empty = False


# ---------------------------------------------------------------------------
# Test scaffolding
# ---------------------------------------------------------------------------


async def _start_workflow_with_worker(
    env: WorkflowEnvironment,
    inp: ApocExportDebouncerInput,
) -> tuple[WorkflowHandle, asyncio.Task]:
    """Boot a worker + start the workflow without awaiting completion.

    The debouncer runs forever by design; tests drive it via signals +
    time skipping and terminate the handle at teardown.
    """
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[ApocExportDebouncerWorkflow],
        activities=[mock_export_project_bundle],
    )
    worker_task = asyncio.create_task(_worker_run(worker))
    handle = await env.client.start_workflow(
        ApocExportDebouncerWorkflow.run,
        inp,
        id=f"apoc-export-debouncer-{uuid.uuid4()}",
        task_queue=QUEUE,
    )
    return handle, worker_task


async def _teardown(handle: WorkflowHandle, worker_task: asyncio.Task) -> None:
    with contextlib.suppress(Exception):
        await handle.terminate()
    worker_task.cancel()
    await asyncio.gather(worker_task, return_exceptions=True)


async def _wait_for_activity_count(count: int, timeout: float = 30.0) -> None:
    """Poll until the expected number of activity calls have landed.

    Activities run outside the workflow, so we need to give the event loop
    a chance to drain them even after time-skipping.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if len(_calls) >= count:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(
        f"expected at least {count} activity calls, got {len(_calls)}: "
        f"{[c.activity for c in _calls]}",
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestDebounceFiresAfterQuiet:
    """Single signal + 30 s of quiet → the backup fires once."""

    @pytest.mark.asyncio
    async def test_fires_chain_after_debounce_window(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_workflow_with_worker(
                env,
                ApocExportDebouncerInput(project_id="proj-1"),
            )
            try:
                await handle.signal(ApocExportDebouncerWorkflow.mutation)
                # Skip past the debounce window + a margin for activity dispatch.
                await env.sleep(35)
                await _wait_for_activity_count(1)
            finally:
                await _teardown(handle, worker_task)

        # One activity per fire: the bundle never travels between activities (2 MiB wall).
        assert [c.activity for c in _calls] == ["export_bundle"]
        assert _calls[0].args[0] == "proj-1"
        assert _calls[0].args[2] == ApocExportDebouncerInput(project_id="proj-1").exporter_version


class TestDebounceResetsOnNewSignal:
    """A second signal inside the quiet window must extend it — NOT wait a
    fixed 30 s from the first signal.

    The scenario below discriminates between three plausible implementations:

    * Fixed 30 s timer from the first signal → fires at t=30.
    * True reset-on-signal (the spec, per roadmap T0.3) → fires at t=35
      (30 s after the last signal at t=5).
    * No-timer-ever / infinite wait → never fires.

    The assertions pin the fire time to the (30, 40) virtual-second window
    so both "fires at t=30" and "never fires" would break the test. The
    fire time is read back from the ``exported_at`` arg the workflow
    passes to ``export_project_bundle`` — that's ``workflow.now()``, which
    under ``start_time_skipping()`` advances with virtual time.
    """

    @pytest.mark.asyncio
    async def test_second_signal_shifts_fire_forward(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_workflow_with_worker(
                env,
                ApocExportDebouncerInput(project_id="proj-1"),
            )
            try:
                # Anchor: record virtual-time origin before the first signal.
                t0 = (await env.get_current_time()).timestamp()

                # Signal #1 at virtual t≈0.
                await handle.signal(ApocExportDebouncerWorkflow.mutation)

                # Advance to virtual t=5 — still well inside the 30 s window.
                await env.sleep(5)
                assert [c.activity for c in _calls] == []

                # Signal #2 at virtual t≈5 — this is what extends the window.
                await handle.signal(ApocExportDebouncerWorkflow.mutation)

                # Advance to virtual t=30. A fixed-timer (not reset) impl
                # would fire here. The reset-on-signal impl must NOT have
                # fired — last signal was at t=5, only 25 s of quiet.
                await env.sleep(25)
                assert [c.activity for c in _calls] == [], (
                    "fire at t=30 would indicate a fixed-30s-from-first-signal "
                    "implementation; reset-on-signal must wait until t=35"
                )

                # Advance to virtual t=40 — 35 s after the last signal. Under
                # reset semantics the fire must have landed at t=35.
                await env.sleep(10)
                await _wait_for_activity_count(1)
            finally:
                await _teardown(handle, worker_task)

        assert [c.activity for c in _calls] == ["export_bundle"]

        # The fire's ``exported_at`` is the activity's second argument: ``workflow.now()`` at the fire.
        exported_at = _calls[0].args[1]
        # Virtual seconds since t0.
        elapsed = exported_at.timestamp() - t0
        # Fire should land around t=35 (30 s after signal at t=5). Under
        # time-skipping the Temporal scheduler coarsens virtual clock
        # advances slightly, so we allow a small tolerance on the upper
        # bound only — the lower bound is hard.
        assert 30 < elapsed < 40, (
            f"expected fire at virtual t≈35 (reset 30s after signal at t=5); "
            f"observed t={elapsed:.1f} which would indicate drift from the "
            f"reset-on-signal semantics"
        )


class TestEmptySubgraphSkipsUpload:
    """An empty project ends the fire with nothing written, and the workflow goes on waiting."""

    @pytest.mark.asyncio
    async def test_no_upload_when_subgraph_empty(self) -> None:
        global _empty
        _empty = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_workflow_with_worker(
                env,
                ApocExportDebouncerInput(project_id="proj-1"),
            )
            try:
                await handle.signal(ApocExportDebouncerWorkflow.mutation)
                await env.sleep(35)
                await _wait_for_activity_count(1)
                # Give the loop a chance to confirm no further activities run.
                await env.sleep(5)
            finally:
                await _teardown(handle, worker_task)

        assert [c.activity for c in _calls] == ["export_bundle"]


class TestMultipleBursts:
    """Two independent bursts (>30 s apart) each produce one fire."""

    @pytest.mark.asyncio
    async def test_two_bursts_two_fires(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_workflow_with_worker(
                env,
                ApocExportDebouncerInput(project_id="proj-1"),
            )
            try:
                await handle.signal(ApocExportDebouncerWorkflow.mutation)
                await env.sleep(35)
                await _wait_for_activity_count(1)

                await handle.signal(ApocExportDebouncerWorkflow.mutation)
                await env.sleep(35)
                await _wait_for_activity_count(2)
            finally:
                await _teardown(handle, worker_task)

        assert [c.activity for c in _calls] == ["export_bundle", "export_bundle"]
