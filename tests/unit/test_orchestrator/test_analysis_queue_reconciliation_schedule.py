"""The orphan analysis-queue sweep is armed on the configuration an installer produces (ADR-164).

ADR-145 measured what a backstop shipped switched off does: nothing, on every install — 258 orphan
lifecycle workflows on the local stand. So this one is pinned ON at every place its default lives
(the setting and the compose file), and ``false`` must REMOVE a schedule an install already has,
since not creating it is the one thing a switched-off flag used to do and on such an install it is
nothing. The general gates (``test_a_switched_off_schedule_is_removed``,
``test_a_scheduled_sweep_fails_fast_on_nondeterminism``) read their rosters from ``main.py`` and
cover this schedule too; this file pins what is particular to it.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from orchestrator_service.config import Settings, settings
from orchestrator_service.main import (
    ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID,
    ensure_analysis_queue_reconciliation_schedule,
)

REPO = Path(__file__).resolve().parents[3]
_SWITCH = "AI_COUNCIL_ANALYSIS_QUEUE_RECONCILIATION_ENABLED"


class TestTheBackstopIsArmedOnTheShippedConfiguration:
    def test_the_setting_defaults_on(self) -> None:
        assert Settings.model_fields["analysis_queue_reconciliation_enabled"].default is True

    def test_compose_does_not_switch_it_off(self) -> None:
        """The compose default is what an install gets when nobody sets the variable."""
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        defaults = re.findall(rf"{_SWITCH}:\s*\$\{{{_SWITCH}:-(\w+)\}}", compose)
        assert defaults == ["true"], defaults

    def test_the_switch_is_documented_for_an_operator(self) -> None:
        assert _SWITCH in (REPO / "infrastructure" / ".env.example").read_text()


class _FakeClient:
    """A Temporal client whose schedule already exists, as it does on every install after one start."""

    def __init__(self) -> None:
        self.created: list[tuple[str, object]] = []
        self.deleted: list[str] = []

    async def create_schedule(self, schedule_id: str, schedule: object) -> None:
        self.created.append((schedule_id, schedule))

    def get_schedule_handle(self, schedule_id: str) -> _FakeHandle:
        return _FakeHandle(self, schedule_id)


class _FakeHandle:
    def __init__(self, client: _FakeClient, schedule_id: str) -> None:
        self._client = client
        self._schedule_id = schedule_id

    async def delete(self) -> None:
        self._client.deleted.append(self._schedule_id)


@pytest.mark.asyncio
async def test_switching_it_off_removes_the_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "analysis_queue_reconciliation_enabled", False)
    client = _FakeClient()

    await ensure_analysis_queue_reconciliation_schedule(client)  # type: ignore[arg-type]

    assert client.created == []
    assert client.deleted == [ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID]


@pytest.mark.asyncio
async def test_switched_on_it_fires_the_sweep_at_the_configured_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "analysis_queue_reconciliation_enabled", True)
    monkeypatch.setattr(settings, "analysis_queue_reconciliation_interval_seconds", 1234)
    client = _FakeClient()

    await ensure_analysis_queue_reconciliation_schedule(client)  # type: ignore[arg-type]

    assert [sid for sid, _ in client.created] == [ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID]
    schedule = client.created[0][1]
    assert schedule.action.workflow == "AnalysisQueueReconciliationSweepWorkflow"  # type: ignore[attr-defined]
    assert schedule.action.id == f"{ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID}-workflow"  # type: ignore[attr-defined]
    [interval] = schedule.spec.intervals  # type: ignore[attr-defined]
    assert interval.every.total_seconds() == 1234  # noqa: PLR2004
