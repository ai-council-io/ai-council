"""Env-gate test for ``ensure_task_lifecycle_reconciliation_schedule`` (T14.3).

The other ``ensure_*`` sweep schedules are unconditional, so the project
convention is to not test them. This one is the exception: terminating
workflows is irreversible, so the schedule is created only when
``AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED`` is true. That gate is
new branching logic and is pinned here — and so is its DEFAULT, because the
default is what every install actually runs (ADR-072), and so is what ``false``
does to an install that already has the schedule: it removes it (ADR-145).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from orchestrator_service.config import Settings, settings
from orchestrator_service.main import (
    TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID,
    ensure_task_lifecycle_reconciliation_schedule,
)

REPO = Path(__file__).resolve().parents[3]


class TestTheBackstopIsArmedOnTheShippedConfiguration:
    """Every delete of a task or a project leaves its lifecycle workflow Running, and this sweep
    is the only thing that ends it — `delete_task` says so in its docstring. Shipped switched off,
    it ran on no install: measured 2026-09-23, 258 orphans on the local stand (263 running, 5 with
    a task row) and 1 on production, whose orchestrator carried the flag as ``false``.
    """

    def test_the_setting_defaults_on(self) -> None:
        assert Settings.model_fields["task_lifecycle_reconciliation_enabled"].default is True

    def test_compose_does_not_switch_it_off(self) -> None:
        """The compose default is what an install gets when nobody sets the variable."""
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        defaults = re.findall(
            r"AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED:\s*"
            r"\$\{AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED:-(\w+)\}",
            compose,
        )
        assert defaults == ["true"], defaults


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
async def test_switching_it_off_removes_the_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The emergency brake must brake an install that already HAS the schedule — not creating
    it is the one thing a switched-off flag used to do, and on such an install it is nothing."""
    monkeypatch.setattr(
        settings, "task_lifecycle_reconciliation_enabled", False,
    )
    client = _FakeClient()
    await ensure_task_lifecycle_reconciliation_schedule(client)  # type: ignore[arg-type]
    assert client.created == []
    assert client.deleted == [TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID]


@pytest.mark.asyncio
async def test_schedule_created_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, "task_lifecycle_reconciliation_enabled", True,
    )
    client = _FakeClient()
    await ensure_task_lifecycle_reconciliation_schedule(client)  # type: ignore[arg-type]
    assert client.created == [TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID]
