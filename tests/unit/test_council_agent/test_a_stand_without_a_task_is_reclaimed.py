"""A stand whose task no longer exists must not live on the disk forever.

``DELETE /api/v1/tasks/{id}`` fires a BEST-EFFORT ``DeleteTask`` at the agent and
then drops the row. When that dispatch does not land — the agent was offline, the
VM was down, the dispatch errored — the directory stays and *nothing remembers it
is owed*: the task row is gone, so Council will never ask again.

The delete handler's docstring names a backstop for exactly this case, "the
orphan-reclaim reconciliation sweep (orchestrator ``task_lifecycle_reconciliation``)".
Reading it shows it reclaims orphaned **Temporal workflows**, not worktrees. The
backstop for the disk was never written.

The agent's own sweep does not close it either. It reaps containers whose stand
is GONE, and it retries stands that were explicitly CONDEMNED (a marker left by a
failed ``DeleteTask``). A stand nobody ever condemned is invisible to both —
which is why ``orphan stand sweep condemned_finished=0 reclaimed=0`` ran every 15
minutes on council-vm-laptop while 31 stands and 2.2 GB sat beside it.

The fix reconciles against the only authority on whether a task exists: Council.
The agent lists what it holds and asks which are still alive; anything Council
does not vouch for is condemned through the existing path, so root-owned
leftovers still reach the root timer.

Direction matters. The agent asks — it is the only party that knows what is on
its disk, and Council has no inventory of stands to drive a sweep from. The
ANSWER is the live subset, never the dead one: a partial or failed answer then
deletes nothing, instead of condemning every stand Council forgot to mention.
"""
from __future__ import annotations

from pathlib import Path

import pytest


class _Dispatcher:
    """The sweep's collaborators, reduced to what the decision needs."""

    def __init__(
        self,
        work_dir: Path,
        *,
        live: set[str] | None = None,
        raises: bool = False,
    ) -> None:
        self._work_dir = work_dir
        self._live = live if live is not None else set()
        self._raises = raises
        self.asked: list[list[str]] = []
        self.condemned: list[str] = []

    async def _ask_council_which_tasks_live(
        self, task_ids: list[str],
    ) -> set[str]:
        self.asked.append(sorted(task_ids))
        if self._raises:
            msg = "council unreachable"
            raise RuntimeError(msg)
        return {i for i in task_ids if i in self._live}

    async def _condemn_stand(self, task_id: str) -> None:
        self.condemned.append(task_id)


def _stand(work_dir: Path, task_id: str, *, age_s: float = 10_000.0) -> Path:
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415

    path = work_dir / f"task-{task_id}"
    path.mkdir(parents=True, exist_ok=True)
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


async def _sweep(dispatcher: _Dispatcher, work_dir: Path) -> int:
    from council_agent.dispatcher import reclaim_stands_without_tasks  # noqa: PLC0415

    return await reclaim_stands_without_tasks(
        dispatcher, work_dir=work_dir, min_age_seconds=3600.0,
    )


@pytest.mark.asyncio
class TestAStandCouncilDoesNotKnowIsCondemned:
    async def test_it_is_condemned(self, tmp_path: Path) -> None:
        _stand(tmp_path, "gone-1")
        dispatcher = _Dispatcher(tmp_path, live=set())

        reclaimed = await _sweep(dispatcher, tmp_path)

        assert dispatcher.condemned == ["gone-1"]
        assert reclaimed == 1

    async def test_a_live_task_is_left_alone(self, tmp_path: Path) -> None:
        _stand(tmp_path, "alive-1")
        dispatcher = _Dispatcher(tmp_path, live={"alive-1"})

        await _sweep(dispatcher, tmp_path)

        assert dispatcher.condemned == []

    async def test_it_asks_about_everything_it_holds(self, tmp_path: Path) -> None:
        _stand(tmp_path, "a")
        _stand(tmp_path, "b")
        dispatcher = _Dispatcher(tmp_path, live={"a"})

        await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == [["a", "b"]]
        assert dispatcher.condemned == ["b"]


@pytest.mark.asyncio
class TestItNeverRacesAFreshStand:
    """A stand is created before its task row is committed and before Council
    can answer for it. Reclaiming on that gap would delete the clone out from
    under a task that is starting up — worse than the leak."""

    async def test_a_young_stand_is_not_touched(self, tmp_path: Path) -> None:
        _stand(tmp_path, "just-created", age_s=5.0)
        dispatcher = _Dispatcher(tmp_path, live=set())

        await _sweep(dispatcher, tmp_path)

        assert dispatcher.condemned == []

    async def test_a_young_stand_is_not_even_asked_about(
        self, tmp_path: Path,
    ) -> None:
        """Cheaper, and it keeps the question honest: the sweep only asks about
        stands it is willing to act on."""
        _stand(tmp_path, "young", age_s=5.0)
        _stand(tmp_path, "old", age_s=10_000.0)
        dispatcher = _Dispatcher(tmp_path, live={"old"})

        await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == [["old"]]


@pytest.mark.asyncio
class TestItFailsClosed:
    """Deleting a user's work because an answer did not arrive is the one
    outcome worse than leaking disk."""

    async def test_an_unanswered_question_condemns_nothing(
        self, tmp_path: Path,
    ) -> None:
        _stand(tmp_path, "gone-1")
        dispatcher = _Dispatcher(tmp_path, raises=True)

        reclaimed = await _sweep(dispatcher, tmp_path)

        assert dispatcher.condemned == []
        assert reclaimed == 0

    async def test_nothing_to_ask_about_asks_nothing(self, tmp_path: Path) -> None:
        dispatcher = _Dispatcher(tmp_path)

        reclaimed = await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == []
        assert reclaimed == 0

    async def test_a_condemn_failure_does_not_stop_the_rest(
        self, tmp_path: Path,
    ) -> None:
        _stand(tmp_path, "bad")
        _stand(tmp_path, "good")

        class _Half(_Dispatcher):
            async def _condemn_stand(self, task_id: str) -> None:
                if task_id == "bad":
                    msg = "permission denied"
                    raise OSError(msg)
                await super()._condemn_stand(task_id)

        dispatcher = _Half(tmp_path, live=set())

        reclaimed = await _sweep(dispatcher, tmp_path)

        assert dispatcher.condemned == ["good"]
        assert reclaimed == 1


@pytest.mark.asyncio
class TestItLooksOnlyAtStands:
    async def test_unrelated_directories_are_ignored(self, tmp_path: Path) -> None:
        """``.condemned`` lives in the same work dir and is the sweep's own
        bookkeeping — treating it as a stand would condemn the marker store."""
        (tmp_path / ".condemned").mkdir()
        (tmp_path / "not-a-stand").mkdir()
        _stand(tmp_path, "real")
        dispatcher = _Dispatcher(tmp_path, live=set())

        await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == [["real"]]

    async def test_a_missing_work_dir_is_not_an_error(self, tmp_path: Path) -> None:
        dispatcher = _Dispatcher(tmp_path)

        assert await _sweep(dispatcher, tmp_path / "nope") == 0


@pytest.mark.asyncio
class TestATaskHomeIsNotAStand:
    """Production, 2026-09-14. A task's private agent home is a SIBLING of its stand
    (`task-<id>.claude`, ADR-084), so the sweep's own prefix test accepted it and asked Council
    about the id `<id>.claude`. state-service refused the malformed UUID (2344 times), the
    agent-gateway handler raised, and the answer failed (586 times) — and since an unanswered
    question reclaims nothing, this sweep had reclaimed NOTHING on that VM since 2026-09-11.

    Both directories here are composed by the production functions, so the test cannot agree
    with the sweep about a layout neither of them has."""

    async def test_the_home_is_not_asked_about_as_its_own_task(self, tmp_path: Path) -> None:
        from council_agent.work_dir_layout import task_home_path  # noqa: PLC0415

        _stand(tmp_path, "abc")
        home = task_home_path(tmp_path, "abc")
        home.mkdir()
        _age(home)
        dispatcher = _Dispatcher(tmp_path, live={"abc"})

        await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == [["abc"]], (
            "the sweep asked about something that is not a task id — the id state-service "
            "refused on production"
        )
        assert dispatcher.condemned == []

    async def test_a_home_left_behind_is_reclaimed_under_its_own_id(
        self, tmp_path: Path,
    ) -> None:
        """The other half: a home whose stand is already gone is disk nobody reclaims, so the
        sweep must ask about it — under the TASK's id, which Council can answer."""
        from council_agent.work_dir_layout import task_home_path  # noqa: PLC0415

        home = task_home_path(tmp_path, "abc")
        home.mkdir(parents=True)
        _age(home)
        dispatcher = _Dispatcher(tmp_path, live=set())

        reclaimed = await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == [["abc"]]
        assert dispatcher.condemned == ["abc"]
        assert reclaimed == 1

    async def test_a_freshly_touched_home_keeps_its_task_out_of_the_sweep(
        self, tmp_path: Path,
    ) -> None:
        """A stand is created before its task row is committed. The home is written on the way
        in, so an old stand beside a new home is a task being SET UP, and the sweep reads the
        conservative half of that answer."""
        from council_agent.work_dir_layout import task_home_path  # noqa: PLC0415

        _stand(tmp_path, "abc")
        task_home_path(tmp_path, "abc").mkdir()  # now, not aged
        dispatcher = _Dispatcher(tmp_path, live=set())

        reclaimed = await _sweep(dispatcher, tmp_path)

        assert dispatcher.asked == []
        assert reclaimed == 0


def _age(path: Path, age_s: float = 10_000.0) -> None:
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415

    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
