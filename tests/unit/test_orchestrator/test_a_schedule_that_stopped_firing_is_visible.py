"""A Temporal schedule that stops firing must be visible from outside the schedule.

## What this does NOT do

It does not restart anything, and it cannot say WHY a schedule stopped. It answers one
question — how late is each schedule's next action — and it is deliberately the only
mechanism here that is NOT itself a Temporal schedule.

## Why it exists, measured 2026-09-10

Three schedules (`rollup-knowledge-access`, `close-stale-sessions`,
`analysis-job-reconciliation`) did not fire between 2026-08-22 and 2026-09-10 — nineteen days.
A single lost row in Temporal's `timer_tasks` blocks every subsequent timer of that workflow,
because Temporal creates a timer task only for the EARLIEST pending timer, so the schedule can
never re-arm. The state lives in Postgres and survived a container rebuild.

Nothing said so. The aggregate the rollup feeds is the only place knowledge-access history
survives monthly partition retention, so the outage was a countdown to unrecoverable loss.

## Three traps this design has to avoid, each measured

1. **`describe` heals its subject.** `temporal schedule describe` sends the scheduler workflow
   a `refresh` signal, which wakes it and makes it act — so a watchdog built on `describe`
   would repair the fault while measuring it and always report health. Measured with a
   control: the polled schedule gained a signal, the untouched neighbour did not. `list` was
   measured the same way and is clean: three calls, zero new signals on either schedule.

2. **A schedule with no next action is NOT healthy.** A paused schedule reports no next action
   time, and so does one whose spec has run out. Publishing `0` for those would file them
   under the healthiest possible reading — the project's own rule against a metric that cannot
   be computed reporting zero.

3. **A deleted schedule must lose its series.** A labelled gauge keeps a label for the life of
   the process, so a schedule that goes away would stay overdue for ever and alarm for ever.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from orchestrator_service import schedule_liveness as mod
from prometheus_client import REGISTRY

_NOW = datetime(2026, 9, 10, 12, 0, tzinfo=UTC)


class _Info:
    def __init__(self, next_times: list[datetime]) -> None:
        self.next_action_times = next_times


class _Listed:
    def __init__(self, sid: str, next_times: list[datetime] | None) -> None:
        self.id = sid
        self.info = _Info(next_times) if next_times is not None else None


class _FakeClient:
    """Only `list_schedules`. `describe` is deliberately a landmine."""

    def __init__(self, listed: list[_Listed]) -> None:
        self._listed = listed
        self.described: list[str] = []

    async def list_schedules(self) -> AsyncIterator[_Listed]:
        async def _gen() -> AsyncIterator[_Listed]:
            for item in self._listed:
                yield item
        return _gen()

    def get_schedule_handle(self, sid: str) -> Any:
        msg = (
            f"the watchdog reached for a handle on {sid!r}; describing a schedule signals its "
            f"workflow and makes it act, so a watchdog that does it repairs the fault it is "
            f"measuring and can only ever report health"
        )
        raise AssertionError(msg)


def _overdue(schedule_id: str) -> float | None:
    return REGISTRY.get_sample_value(
        "ai_council_temporal_schedule_overdue_seconds", {"schedule_id": schedule_id},
    )


@pytest.mark.asyncio
class TestLatenessIsPublished:
    async def test_a_schedule_whose_next_action_is_past_reports_how_late(self) -> None:
        client = _FakeClient([_Listed("rollup", [_NOW - timedelta(minutes=45)])])
        await mod.publish_schedule_liveness(client, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("rollup") == pytest.approx(2700.0)

    async def test_a_healthy_schedule_reports_zero_rather_than_a_negative(self) -> None:
        """The control. Without it, "late" and "on time" could share one branch and the
        gauge would drift negative on every healthy schedule."""
        client = _FakeClient([_Listed("healthy", [_NOW + timedelta(minutes=10)])])
        await mod.publish_schedule_liveness(client, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("healthy") == 0.0

    async def test_the_earliest_pending_action_is_the_one_that_counts(self) -> None:
        client = _FakeClient([
            _Listed("many", [_NOW - timedelta(minutes=5), _NOW + timedelta(hours=3)]),
        ])
        await mod.publish_schedule_liveness(client, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("many") == pytest.approx(300.0)


@pytest.mark.asyncio
class TestWhatItRefusesToClaim:
    async def test_a_schedule_with_no_next_action_is_not_called_healthy(self) -> None:
        """Trap 2. A paused schedule has no next action, and so does one whose spec ran out.
        Zero would file both under the healthiest reading this gauge can print."""
        client = _FakeClient([_Listed("paused", [])])
        await mod.publish_schedule_liveness(client, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("paused") is None

    async def test_a_listing_that_lost_its_info_is_not_called_healthy(self) -> None:
        client = _FakeClient([_Listed("no_info", None)])
        await mod.publish_schedule_liveness(client, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("no_info") is None

    async def test_the_watchdog_never_describes_a_schedule(self) -> None:
        """Trap 1, as a landmine rather than an assertion: the fake raises if touched."""
        client = _FakeClient([_Listed("rollup2", [_NOW - timedelta(minutes=1)])])
        await mod.publish_schedule_liveness(client, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("rollup2") == pytest.approx(60.0)


@pytest.mark.asyncio
class TestAVanishedScheduleStopsAlarming:
    async def test_a_schedule_that_disappears_loses_its_series(self) -> None:
        """Trap 3. A labelled gauge holds its label for the life of the process, so a deleted
        schedule would report its last lateness for ever — and, being overdue, alarm for ever.
        Two passes: present, then gone."""
        late = _FakeClient([
            _Listed("kept", [_NOW - timedelta(minutes=2)]),
            _Listed("removed", [_NOW - timedelta(minutes=2)]),
        ])
        await mod.publish_schedule_liveness(late, now=_NOW)  # type: ignore[arg-type]
        assert _overdue("removed") == pytest.approx(120.0)

        await mod.publish_schedule_liveness(
            _FakeClient([_Listed("kept", [_NOW - timedelta(minutes=2)])]),  # type: ignore[arg-type]
            now=_NOW,
        )
        assert _overdue("removed") is None, (
            "a deleted schedule kept its label and would stay overdue for ever"
        )
        assert _overdue("kept") == pytest.approx(120.0), (
            "the sweep took a live schedule with it — the control that keeps the fix honest"
        )
