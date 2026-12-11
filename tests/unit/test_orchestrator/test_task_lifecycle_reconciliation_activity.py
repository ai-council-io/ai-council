"""Tests for the orphan TaskLifecycleWorkflow reconciliation activity (T14.3, KI-2).

The activity lists Running ``TaskLifecycleWorkflow``s via the Temporal
visibility API and terminates the orphaned ones (task row gone AND older
than the age floor). Both seams — the Temporal client
(``_resolve_temporal_client``) and the state-DB lookup
(``_task_row_exists``) — are monkeypatched so the gate logic is exercised
without a live Temporal / state-service.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from orchestrator_service.activities import task_lifecycle_reconciliation as mod


class _FakeWF:
    def __init__(
        self,
        wf_id: str,
        run_id: str,
        start_time: datetime,
        memo: dict | None = None,
    ) -> None:
        self.id = wf_id
        self.run_id = run_id
        self.start_time = start_time
        self._memo = memo or {}

    async def memo(self) -> dict:
        # Mirrors temporalio WorkflowExecution.memo() (async, decoded dict).
        return self._memo


class _FakeHandle:
    def __init__(self, owner: _FakeClient, wf_id: str, run_id: str | None) -> None:
        self._owner = owner
        self._wf_id = wf_id
        self._run_id = run_id

    async def terminate(self, reason: str) -> None:
        self._owner.terminated.append((self._wf_id, self._run_id, reason))


class _FakeClient:
    def __init__(self, wfs: list[_FakeWF]) -> None:
        self._wfs = wfs
        self.terminated: list[tuple[str, str | None, str]] = []
        self.last_query: str | None = None

    def list_workflows(self, query: str) -> AsyncIterator[_FakeWF]:
        self.last_query = query

        async def _gen() -> AsyncIterator[_FakeWF]:
            for wf in self._wfs:
                yield wf

        return _gen()

    def get_workflow_handle(
        self, wf_id: str, run_id: str | None = None,
    ) -> _FakeHandle:
        return _FakeHandle(self, wf_id, run_id)


def _old() -> datetime:
    # Far older than the 3600s default floor.
    return datetime.now(UTC) - timedelta(hours=2)


def _young() -> datetime:
    return datetime.now(UTC) - timedelta(seconds=30)


def _wire(
    monkeypatch: pytest.MonkeyPatch,
    wfs: list[_FakeWF],
    rows: dict[str, bool | None],
) -> _FakeClient:
    client = _FakeClient(wfs)
    monkeypatch.setattr(mod, "_resolve_temporal_client", lambda: client)

    async def _fake_row_exists(task_id: str) -> bool | None:
        return rows.get(task_id, False)

    monkeypatch.setattr(mod, "_task_row_exists", _fake_row_exists)
    return client


@pytest.mark.asyncio
async def test_terminates_orphan_old_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old())]
    client = _wire(monkeypatch, wfs, {"t1": False})  # row absent → orphan

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.examined == 1
    assert result.terminated == 1
    assert result.terminated_task_ids == ["t1"]
    assert client.terminated == [("task-lifecycle-t1", "run-1", mod._TERMINATE_REASON)]
    # Visibility query targets only Running lifecycle workflows.
    assert "TaskLifecycleWorkflow" in (client.last_query or "")
    assert "Running" in (client.last_query or "")


@pytest.mark.asyncio
async def test_skips_active_workflow(monkeypatch: pytest.MonkeyPatch) -> None:
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old())]
    client = _wire(monkeypatch, wfs, {"t1": True})  # row exists → active

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.skipped_active == 1
    assert result.terminated == 0
    assert client.terminated == []


@pytest.mark.asyncio
async def test_skips_young_workflow_without_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Young workflow: never even looked up (create-race guard), never killed.
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _young())]
    client = _wire(monkeypatch, wfs, {"t1": False})

    lookups: list[str] = []
    orig = mod._task_row_exists

    async def _tracking(task_id: str) -> bool | None:
        lookups.append(task_id)
        return await orig(task_id)

    monkeypatch.setattr(mod, "_task_row_exists", _tracking)

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.skipped_young == 1
    assert result.terminated == 0
    assert client.terminated == []
    assert lookups == []  # age gate short-circuits before the state lookup


@pytest.mark.asyncio
async def test_failsafe_on_uncertain_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lookup failure (None) must NEVER terminate — fail safe.
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old())]
    client = _wire(monkeypatch, wfs, {"t1": None})

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.failed == 1
    assert result.terminated == 0
    assert client.terminated == []


def _capture_reclaims(monkeypatch: pytest.MonkeyPatch, *, ok: bool) -> list[tuple]:
    """Patch the worktree-reclaim seam to record (vm_id, task_id) calls and
    return ``ok`` (clean dispatch) without touching agent-gateway."""
    calls: list[tuple] = []

    async def _fake_reclaim(vm_id: str, task_id: str) -> bool:
        calls.append((vm_id, task_id))
        return ok

    monkeypatch.setattr(mod, "_reclaim_worktree", _fake_reclaim)
    return calls


@pytest.mark.asyncio
async def test_reclaims_orphan_worktree_with_vm_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Orphan tagged with a vm_id memo → terminate AND reclaim its worktree.
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old(), memo={"vm_id": "vm-1"})]
    client = _wire(monkeypatch, wfs, {"t1": False})
    calls = _capture_reclaims(monkeypatch, ok=True)

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.terminated == 1
    assert result.worktrees_reclaimed == 1
    assert calls == [("vm-1", "t1")]
    assert client.terminated == [("task-lifecycle-t1", "run-1", mod._TERMINATE_REASON)]


@pytest.mark.asyncio
async def test_no_reclaim_without_vm_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pre-memo orphan (no vm_id) → still terminated, but no reclaim attempt
    # (we never claim a cleanup we can't target).
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old())]  # no memo
    _wire(monkeypatch, wfs, {"t1": False})
    calls = _capture_reclaims(monkeypatch, ok=True)

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.terminated == 1
    assert result.worktrees_reclaimed == 0
    assert calls == []


@pytest.mark.asyncio
async def test_reclaim_failure_not_counted_and_does_not_block_terminate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Agent offline → reclaim returns False → not counted, but the workflow
    # is still terminated (the two are independent).
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old(), memo={"vm_id": "vm-9"})]
    client = _wire(monkeypatch, wfs, {"t1": False})
    calls = _capture_reclaims(monkeypatch, ok=False)

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.terminated == 1
    assert result.worktrees_reclaimed == 0
    assert calls == [("vm-9", "t1")]
    assert client.terminated == [("task-lifecycle-t1", "run-1", mod._TERMINATE_REASON)]


@pytest.mark.asyncio
async def test_active_workflow_not_reclaimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Row exists (active task) → never reclaim its worktree (the task is live).
    wfs = [_FakeWF("task-lifecycle-t1", "run-1", _old(), memo={"vm_id": "vm-1"})]
    _wire(monkeypatch, wfs, {"t1": True})
    calls = _capture_reclaims(monkeypatch, ok=True)

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.skipped_active == 1
    assert result.worktrees_reclaimed == 0
    assert calls == []


@pytest.mark.asyncio
async def test_ignores_non_lifecycle_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A workflow id we can't parse a task_id from is never acted on.
    wfs = [_FakeWF("some-other-workflow", "run-1", _old())]
    client = _wire(monkeypatch, wfs, {})

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.examined == 1
    assert result.terminated == 0
    assert result.skipped_active == 0
    assert result.skipped_young == 0
    assert client.terminated == []


@pytest.mark.asyncio
async def test_terminated_ids_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    n = mod._MAX_TERMINATED_IDS_IN_OUTPUT + 5
    wfs = [_FakeWF(f"task-lifecycle-t{i}", f"run-{i}", _old()) for i in range(n)]
    client = _wire(monkeypatch, wfs, {})  # all absent → all orphans

    result = await mod.sweep_orphan_task_lifecycle_workflows()

    assert result.terminated == n  # exact count is uncapped
    assert len(result.terminated_task_ids) == mod._MAX_TERMINATED_IDS_IN_OUTPUT
    assert len(client.terminated) == n


@pytest.mark.asyncio
async def test_raises_without_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "_resolve_temporal_client", lambda: None)
    with pytest.raises(RuntimeError, match="Temporal client unavailable"):
        await mod.sweep_orphan_task_lifecycle_workflows()
