"""A finished task's stack is stopped; its stand is not touched.

2026-08-10: task 55ece313 finished and left **25 containers** running inside its
stand — the ai-council compose stack the worker had brought up for a browser
check. Nothing stopped it. `reclaim_stands_without_tasks` only acts when the task
ROW is gone, and the disk-pressure reclaim only drops a container when space runs
short, so a finished task's runtime simply kept running: RAM, CPU and 25 healthchecks
for work that was over.

The three things this must NOT do, each of which would be a worse bug than the one
it fixes:

* **not remove the stand** — "a stand lives while its task row lives; deletion is
  the user's explicit signal" is a decision, not an oversight: the diff is still
  worth reading after the task is done;
* **not remove the container** — that would drop the inner image store too, so
  coming back to the task would mean a full cold rebuild;
* **not touch a task that is still working** — stopping the stack a worker is
  verifying against would break the very thing it is checking.

So the action is exactly `workspace-env down` inside a stand whose task Council
reports terminal: reversible, and the next turn's `workspace-env up` is fast
because every image is still local.
"""
from __future__ import annotations

import pytest
from council_agent.dispatcher import stop_finished_task_stacks


class _Dispatcher:
    """The collaborators the teardown needs, and nothing else."""

    def __init__(
        self,
        *,
        finished: list[str],
        running_stacks: dict[str, int] | None = None,
        raises: bool = False,
    ) -> None:
        self._finished = finished
        self._running = running_stacks or {}
        self._raises = raises
        self.asked: list[list[str]] = []
        self.stopped: list[str] = []
        self.removed: list[str] = []

    async def _ask_council_which_tasks_finished(
        self, task_ids: list[str],
    ) -> set[str]:
        self.asked.append(sorted(task_ids))
        if self._raises:
            msg = "council unreachable"
            raise RuntimeError(msg)
        return {i for i in task_ids if i in self._finished}

    async def _running_stack_size(self, task_id: str) -> int:
        return self._running.get(task_id, 0)

    async def _stop_task_stack(self, task_id: str) -> bool:
        self.stopped.append(task_id)
        return True

    # Present so a test can prove it is never called.
    async def _drop_task_container(self, task_id: str) -> bool:
        self.removed.append(task_id)
        return True


@pytest.mark.asyncio
class TestItStopsWhatIsPointless:
    async def test_a_finished_task_with_a_running_stack_is_stopped(self) -> None:
        d = _Dispatcher(finished=["t1"], running_stacks={"t1": 25})

        stopped = await stop_finished_task_stacks(d, task_ids=["t1"])

        assert stopped == 1
        assert d.stopped == ["t1"]

    async def test_it_never_removes_the_container_or_the_stand(self) -> None:
        """The stand and the inner image store are what make coming back cheap."""
        d = _Dispatcher(finished=["t1"], running_stacks={"t1": 25})

        await stop_finished_task_stacks(d, task_ids=["t1"])

        assert d.removed == []

    async def test_several_finished_stacks_all_come_down(self) -> None:
        d = _Dispatcher(
            finished=["t1", "t2"], running_stacks={"t1": 25, "t2": 3},
        )

        stopped = await stop_finished_task_stacks(d, task_ids=["t1", "t2", "t3"])

        assert stopped == 2
        assert sorted(d.stopped) == ["t1", "t2"]


@pytest.mark.asyncio
class TestItLeavesEverythingElseAlone:
    async def test_a_working_task_is_never_stopped(self) -> None:
        d = _Dispatcher(finished=[], running_stacks={"t1": 25})

        stopped = await stop_finished_task_stacks(d, task_ids=["t1"])

        assert stopped == 0
        assert d.stopped == []

    async def test_a_finished_task_with_nothing_running_is_not_poked(self) -> None:
        """Every pass would otherwise exec into every finished stand forever. The
        cheap check first keeps a quarter-hourly sweep quiet."""
        d = _Dispatcher(finished=["t1"], running_stacks={"t1": 0})

        stopped = await stop_finished_task_stacks(d, task_ids=["t1"])

        assert stopped == 0
        assert d.stopped == []

    async def test_council_unreachable_stops_nothing(self) -> None:
        """Same posture as the orphan sweep: no answer, no action."""
        d = _Dispatcher(finished=["t1"], running_stacks={"t1": 25}, raises=True)

        stopped = await stop_finished_task_stacks(d, task_ids=["t1"])

        assert stopped == 0
        assert d.stopped == []

    async def test_no_stands_asks_nothing(self) -> None:
        d = _Dispatcher(finished=[])

        stopped = await stop_finished_task_stacks(d, task_ids=[])

        assert stopped == 0
        assert d.asked == []
