"""The allowance a unit of work runs under reaches every subprocess wait inside it.

Every layer in a path is a cap, and the SHORTEST one wins — with an error that names that layer
rather than the cause. For a gRPC call the server's cap must fire first, so the transport deadline
is set LONGER than the budget (``deadline_for_budget``). For a subprocess inside a Temporal
activity the relation is the other way round: the activity is the outer cap, and if it fires first
Temporal cancels the activity, the child is signalled mid-write, and the record says "cancelled"
where it should say which command ran out of time and why.

2026-09-20: ``refresh_branch_refs`` ran under a 600 s ``start_to_close`` and waited on a
``git fetch`` allowed 1 800 s. Temporal fired first on every heavy pass; each cancelled fetch left
a ~300 MB ``tmp_pack_*`` behind, and 171 of them filled the production disk.

``work_allowance`` is the mechanism: an allowance opened once per unit of work (for an activity,
by the orchestrator's worker interceptor), read by ``bounded_timeout`` at every wait. These tests
pin the arithmetic; the interceptor and the sites are pinned where they live.
"""
from __future__ import annotations

import asyncio

import pytest
from ai_council_shared import work_allowance as mod
from ai_council_shared.work_allowance import allowance, bounded_timeout, remaining


class _Clock:
    """A monotonic clock the test moves by hand — elapsed time is the input under test."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(mod, "_now", c)
    return c


class TestOutsideAnyAllowance:
    """Nothing opened one — a service that is not a Temporal worker, or a plain test."""

    def test_nothing_remains_to_be_counted(self) -> None:
        assert remaining() is None

    def test_a_requested_timeout_passes_through_untouched(self) -> None:
        """The shared helpers are also called outside activities; there they behave as they
        always have. A cap nobody asked for would be a behaviour change with no cause."""
        assert bounded_timeout(1_800.0) == 1_800.0


class TestInsideAnAllowance:
    def test_the_wait_ends_before_the_allowance_does(self, clock: _Clock) -> None:
        """The production shape: a 600 s activity, a git allowed 1 800 s. The git must be stopped
        by US, with room left to signal it, wait out its grace and report."""
        with allowance(600.0):
            capped = bounded_timeout(1_800.0)

        assert capped < 600.0
        assert capped == pytest.approx(600.0 - mod.RESERVE_CAP_S)

    def test_a_shorter_request_is_not_stretched(self, clock: _Clock) -> None:
        """A cap only ever SHORTENS: a 30 s ``git rev-parse`` stays a 30 s rev-parse."""
        with allowance(600.0):
            assert bounded_timeout(30.0) == 30.0

    def test_elapsed_time_is_spent(self, clock: _Clock) -> None:
        """What is left, not what was granted: the second fetch of a loop gets the remainder."""
        with allowance(600.0):
            clock.now += 400.0
            assert bounded_timeout(1_800.0) == pytest.approx(200.0 - mod.RESERVE_CAP_S)

    def test_a_spent_allowance_gives_zero_never_a_negative(self, clock: _Clock) -> None:
        """``asyncio.wait_for`` with a non-positive timeout ends the wait at once; a negative
        number reaching a subprocess API would be a second, different error."""
        with allowance(600.0):
            clock.now += 10_000.0
            assert bounded_timeout(1_800.0) == 0.0
            assert remaining() == 0.0

    def test_the_reserve_scales_down_for_a_short_allowance(self, clock: _Clock) -> None:
        """A fixed 30 s reserve would zero every wait in a 30 s activity. A fraction keeps a
        short activity working and still leaves it time to report."""
        with allowance(10.0):
            capped = bounded_timeout(1_800.0)

        assert 0.0 < capped < 10.0
        assert capped == pytest.approx(10.0 * (1 - mod.RESERVE_FRACTION))

    @pytest.mark.parametrize("total", [None, 0.0, -5.0])
    def test_no_budget_opens_no_allowance(self, clock: _Clock, total: float | None) -> None:
        """An activity dispatched without ``start_to_close`` has no cap of Temporal's to beat."""
        with allowance(total):
            assert remaining() is None
            assert bounded_timeout(1_800.0) == 1_800.0


class TestNesting:
    def test_an_inner_allowance_cannot_extend_the_outer_one(self, clock: _Clock) -> None:
        """Whatever a helper opens inside an activity, Temporal's cap still stands."""
        with allowance(100.0), allowance(10_000.0):
            assert bounded_timeout(1_800.0) == pytest.approx(100.0 - mod.RESERVE_FRACTION * 100.0)

    def test_an_inner_allowance_can_tighten(self, clock: _Clock) -> None:
        with allowance(600.0), allowance(60.0):
            assert bounded_timeout(1_800.0) == pytest.approx(60.0 - mod.RESERVE_FRACTION * 60.0)

    def test_leaving_restores_the_outer_allowance(self, clock: _Clock) -> None:
        with allowance(600.0):
            with allowance(60.0):
                pass
            assert bounded_timeout(1_800.0) == pytest.approx(600.0 - mod.RESERVE_CAP_S)
        assert remaining() is None


@pytest.mark.asyncio
class TestPropagation:
    async def test_a_task_started_inside_sees_the_allowance(self, clock: _Clock) -> None:
        """Activities fan out — ``prepare_project_root`` clones repositories in tasks. A context
        variable is copied into every task created inside it, which is why this is one."""
        seen: list[float | None] = []

        async def _child() -> None:
            seen.append(remaining())

        with allowance(600.0):
            await asyncio.create_task(_child())

        assert seen == [pytest.approx(600.0 - mod.RESERVE_CAP_S)]

    async def test_a_task_started_outside_does_not(self, clock: _Clock) -> None:
        """The reverse, so the first test cannot pass by the variable being global."""
        seen: list[float | None] = []

        async def _child() -> None:
            seen.append(remaining())

        task = asyncio.create_task(_child())
        with allowance(600.0):
            await task

        assert seen == [None]
