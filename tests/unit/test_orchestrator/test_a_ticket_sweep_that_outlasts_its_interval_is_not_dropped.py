"""A ticket sweep that outlasts its interval delays the next one; it does not cancel it (ADR-174).

The sweep waits for the distillation of its own batch on the host worker (``run_ticket_distill``),
so during an import it runs longer than the 15-minute interval. Measured 2026-09-29 on the stand,
the 00:00Z sweep over keycloak/keycloak (``temporal workflow show``, activity times): 3 minutes of
``sync_ticket_source``, then five ``run_ticket_distill`` batches of five tickets, 16 minutes, the
whole sweep 19. Under the SKIP overlap policy the 00:15 fire was dropped (``temporal schedule
list``: last run 00:00, next 00:30), so for as long as an import lasted, the listing and the re-read
of older readings ran every 30 minutes instead of 15, and the distillation slice waited with them.

BUFFER_ONE keeps that fire and starts it the moment the running sweep ends: never two sweeps at
once, never more than one waiting. What it does not change: a sweep that is quick (nothing to
distill) still runs every interval, and the pace of distillation itself is the host worker's.

What this does not see: whether Temporal honours the policy — that is the server's contract, and the
stand shows it (a sweep started right after one that outlasted the interval).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from orchestrator_service import main as orchestrator_main
from orchestrator_service.config import settings
from orchestrator_service.main import ensure_ticket_source_poll_schedule
from temporalio.client import Schedule, ScheduleOverlapPolicy


async def _registered_schedule(monkeypatch: pytest.MonkeyPatch) -> Schedule:
    """The schedule ``main.py`` registers, as a first install creates it."""
    monkeypatch.setattr(settings, "ticket_source_poll_enabled", True)
    client = MagicMock()
    client.create_schedule = AsyncMock()
    await ensure_ticket_source_poll_schedule(client)
    client.create_schedule.assert_awaited_once()
    schedule_id, schedule = client.create_schedule.await_args.args
    assert schedule_id == orchestrator_main.TICKET_SOURCE_POLL_SCHEDULE_ID
    assert isinstance(schedule, Schedule)
    return schedule


async def test_a_fire_that_lands_during_a_sweep_waits_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    schedule = await _registered_schedule(monkeypatch)

    assert schedule.policy.overlap == ScheduleOverlapPolicy.BUFFER_ONE, (
        f"the ticket sweep is scheduled with {schedule.policy.overlap!r}: a sweep that waits for "
        "its distillation past the interval makes SKIP drop the next fire, and an import then "
        "syncs every other interval"
    )


async def test_the_interval_is_still_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the policy changed, the cadence of a quick sweep did not."""
    schedule = await _registered_schedule(monkeypatch)

    (interval,) = schedule.spec.intervals
    assert interval.every.total_seconds() == settings.ticket_source_poll_interval_seconds
