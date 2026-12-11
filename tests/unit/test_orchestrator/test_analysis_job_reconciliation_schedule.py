"""Env-gate test for ``ensure_analysis_job_reconciliation_schedule``.

Mirrors ``test_task_lifecycle_reconciliation_schedule.py``, with the polarity
reversed: this sweep is created BY DEFAULT and the flag is a kill-switch. Both
directions are pinned because both are load-bearing — an install that silently
lost the schedule is back to the condition the sweep exists to end (a stuck
analysis and a running one look identical), and a kill-switch that does not kill
is not one.
"""
from __future__ import annotations

import pytest
from orchestrator_service.config import Settings, settings
from orchestrator_service.main import (
    ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID,
    ensure_analysis_job_reconciliation_schedule,
)


class _FakeClient:
    """A Temporal client whose schedule already exists, as it does on every install after one start."""

    def __init__(self) -> None:
        self.created: list[str] = []
        self.deleted: list[str] = []

    async def create_schedule(self, schedule_id: str, schedule: object) -> None:
        self.created.append(schedule_id)

    def get_schedule_handle(self, schedule_id: str) -> _FakeHandle:
        return _FakeHandle(self, schedule_id)


class _FakeHandle:
    def __init__(self, client: _FakeClient, schedule_id: str) -> None:
        self._client = client
        self._schedule_id = schedule_id

    async def delete(self) -> None:
        self._client.deleted.append(self._schedule_id)


@pytest.mark.asyncio
async def test_the_schedule_exists_without_anyone_opting_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "analysis_job_reconciliation_enabled", True)
    client = _FakeClient()
    await ensure_analysis_job_reconciliation_schedule(client)  # type: ignore[arg-type]
    assert client.created == [ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID]


def test_the_default_is_on() -> None:
    """Read off the settings class, not restated: a default flipped to False
    would leave the sweep shipped-but-absent, which reads as installed."""
    assert Settings.model_fields["analysis_job_reconciliation_enabled"].default is True


@pytest.mark.asyncio
async def test_the_kill_switch_kills(monkeypatch: pytest.MonkeyPatch) -> None:
    """Against a client that HAS the schedule. The earlier form asserted ``created == []`` on
    a client with none, where a switch that cannot kill and one that can look identical."""
    monkeypatch.setattr(settings, "analysis_job_reconciliation_enabled", False)
    client = _FakeClient()
    await ensure_analysis_job_reconciliation_schedule(client)  # type: ignore[arg-type]
    assert client.created == []
    assert client.deleted == [ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID]
