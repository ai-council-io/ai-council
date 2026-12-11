"""A project's analysis queue ends when the project is gone (ADR-164).

Every project gets one immortal ``analysis-queue-<project_id>`` workflow (ADR-052): it never
returns, it only continues as new. Deleting a project removes its rows from every store and never
reaches Temporal, so the queue waited forever for a signal nobody would send: on the local stand,
2026-09-24, 166 of 194 running queues belonged to projects that no longer existed, the oldest from
2026-07-10.

The sweep ends a queue only when three independent answers agree — the project row is ABSENT, the
queue is older than the age floor, and the queue itself says it holds no job — and it treats every
unanswered question as "leave it". Both seams (the Temporal client and the state-service lookup)
are replaced, so the gate logic runs without a live Temporal or state-service.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from orchestrator_service.activities import analysis_queue_reconciliation as mod
from orchestrator_service.analysis_request import ACTIVE_JOB_IDS_QUERY, queue_workflow_id


class _FakeWF:
    def __init__(self, wf_id: str, run_id: str, start_time: datetime | None) -> None:
        self.id = wf_id
        self.run_id = run_id
        self.start_time = start_time


class _FakeHandle:
    def __init__(self, owner: _FakeClient, wf_id: str, run_id: str | None) -> None:
        self._owner = owner
        self._wf_id = wf_id
        self._run_id = run_id

    async def query(self, query: object, *, result_type: object = None) -> list[str]:
        assert (query, result_type) == (ACTIVE_JOB_IDS_QUERY, list[str]), (query, result_type)
        self._owner.queried.append(self._wf_id)
        answer = self._owner.active_jobs.get(self._wf_id, [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def terminate(self, reason: str) -> None:
        if self._wf_id in self._owner.refuse_terminate:
            raise RuntimeError("terminate refused")
        self._owner.terminated.append((self._wf_id, self._run_id, reason))


class _FakeClient:
    def __init__(
        self,
        wfs: list[_FakeWF],
        active_jobs: dict[str, list[str] | Exception] | None = None,
        refuse_terminate: set[str] | None = None,
    ) -> None:
        self._wfs = wfs
        self.active_jobs = active_jobs or {}
        self.refuse_terminate = refuse_terminate or set()
        self.terminated: list[tuple[str, str | None, str]] = []
        self.queried: list[str] = []
        self.last_query: str | None = None

    def list_workflows(self, query: str) -> AsyncIterator[_FakeWF]:
        self.last_query = query

        async def _gen() -> AsyncIterator[_FakeWF]:
            for wf in self._wfs:
                yield wf

        return _gen()

    def get_workflow_handle(self, wf_id: str, run_id: str | None = None) -> _FakeHandle:
        return _FakeHandle(self, wf_id, run_id)


class _FakeRows:
    """What state-service says about each project: True present, False gone, None no answer."""

    def __init__(self, rows: dict[str, bool | None]) -> None:
        self._rows = rows
        self.asked: list[str] = []
        self.closed = 0

    async def exists(self, project_id: str) -> bool | None:
        self.asked.append(project_id)
        return self._rows.get(project_id, True)

    async def close(self) -> None:
        self.closed += 1


def _old() -> datetime:
    return datetime.now(UTC) - timedelta(hours=5)


def _young() -> datetime:
    return datetime.now(UTC) - timedelta(seconds=30)


def _queue(project_id: str, start: datetime | None = None, run: str = "run-1") -> _FakeWF:
    return _FakeWF(queue_workflow_id(project_id), run, _old() if start is None else start)


def _wire(
    monkeypatch: pytest.MonkeyPatch,
    client: _FakeClient,
    rows: dict[str, bool | None],
) -> _FakeRows:
    fake_rows = _FakeRows(rows)
    monkeypatch.setattr(mod, "_resolve_temporal_client", lambda: client)
    monkeypatch.setattr(mod, "_open_project_rows", lambda: fake_rows)
    return fake_rows


@pytest.mark.asyncio
async def test_a_queue_whose_project_is_gone_is_terminated(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient([_queue("gone")])
    _wire(monkeypatch, client, {"gone": False})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.examined, result.terminated) == (1, 1)
    assert result.terminated_project_ids == ["gone"]
    assert client.terminated == [(queue_workflow_id("gone"), "run-1", mod.TERMINATE_REASON)]
    assert "AnalysisQueueWorkflow" in (client.last_query or "")
    assert "Running" in (client.last_query or "")


@pytest.mark.asyncio
async def test_a_live_project_keeps_its_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the same old, idle queue survives when its project row is there."""
    client = _FakeClient([_queue("live")])
    _wire(monkeypatch, client, {"live": True})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.skipped_live, result.terminated) == (1, 0)
    assert client.terminated == []


@pytest.mark.asyncio
async def test_a_young_queue_is_not_even_looked_up(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient([_queue("gone", start=_young())])
    rows = _wire(monkeypatch, client, {"gone": False})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.skipped_young, result.terminated) == (1, 0)
    assert rows.asked == []
    assert client.terminated == []


@pytest.mark.asyncio
async def test_a_queue_with_no_start_time_counts_as_young(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient([_FakeWF(queue_workflow_id("gone"), "run-1", None)])
    _wire(monkeypatch, client, {"gone": False})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.skipped_young, result.terminated) == (1, 0)


@pytest.mark.asyncio
async def test_an_unanswered_lookup_ends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """"state-service did not answer" must never read as "the project is gone"."""
    client = _FakeClient([_queue("unsure")])
    _wire(monkeypatch, client, {"unsure": None})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.uncertain, result.terminated) == (1, 0)
    assert client.terminated == []


@pytest.mark.asyncio
async def test_a_queue_still_holding_work_is_left_to_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    """A queue drains a gone project's jobs by failing them itself (late resolve); the next sweep
    finds it idle. Ending it mid-drain would leave those rows for the job sweep to guess about."""
    client = _FakeClient([_queue("gone")], active_jobs={queue_workflow_id("gone"): ["job-1"]})
    _wire(monkeypatch, client, {"gone": False})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.skipped_busy, result.terminated) == (1, 0)
    assert client.terminated == []


@pytest.mark.asyncio
async def test_a_queue_that_will_not_answer_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient(
        [_queue("gone")], active_jobs={queue_workflow_id("gone"): RuntimeError("no poller")},
    )
    _wire(monkeypatch, client, {"gone": False})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.uncertain, result.terminated) == (1, 0)
    assert client.terminated == []


@pytest.mark.asyncio
async def test_the_project_is_asked_before_the_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """A live project's queue is never queried: the cheap answer that already decides comes first."""
    client = _FakeClient([_queue("live")])
    _wire(monkeypatch, client, {"live": True})

    await mod.sweep_orphan_analysis_queues()

    assert client.queried == []


@pytest.mark.asyncio
async def test_one_refused_termination_does_not_stop_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient(
        [_queue("first"), _queue("second")], refuse_terminate={queue_workflow_id("first")},
    )
    _wire(monkeypatch, client, {"first": False, "second": False})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.failed, result.terminated) == (1, 1)
    assert result.terminated_project_ids == ["second"]


@pytest.mark.asyncio
async def test_an_id_that_names_no_project_is_never_touched(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient([_FakeWF("something-else", "run-1", _old())])
    rows = _wire(monkeypatch, client, {})

    result = await mod.sweep_orphan_analysis_queues()

    assert (result.examined, result.terminated) == (1, 0)
    assert rows.asked == []
    assert client.terminated == []


@pytest.mark.asyncio
async def test_the_state_channel_is_closed_even_when_the_listing_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Broken(_FakeClient):
        def list_workflows(self, query: str) -> AsyncIterator[_FakeWF]:
            async def _gen() -> AsyncIterator[_FakeWF]:
                raise RuntimeError("visibility down")
                yield  # pragma: no cover — makes this an async generator

            return _gen()

    rows = _wire(monkeypatch, _Broken([]), {})

    with pytest.raises(RuntimeError, match="visibility down"):
        await mod.sweep_orphan_analysis_queues()

    assert rows.closed == 1


@pytest.mark.asyncio
async def test_no_temporal_client_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    """A swallowed no-op would hide a broken sweep for good."""
    monkeypatch.setattr(mod, "_resolve_temporal_client", lambda: None)

    with pytest.raises(RuntimeError, match="Temporal client"):
        await mod.sweep_orphan_analysis_queues()


@pytest.mark.asyncio
async def test_the_id_list_is_capped_and_the_count_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    gone = [f"p{i}" for i in range(mod.MAX_TERMINATED_IDS_IN_OUTPUT + 5)]
    client = _FakeClient([_queue(pid) for pid in gone])
    _wire(monkeypatch, client, dict.fromkeys(gone, False))

    result = await mod.sweep_orphan_analysis_queues()

    assert result.terminated == len(gone)
    assert len(result.terminated_project_ids) == mod.MAX_TERMINATED_IDS_IN_OUTPUT
