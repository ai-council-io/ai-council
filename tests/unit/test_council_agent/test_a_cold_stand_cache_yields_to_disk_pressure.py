"""A stand's image cache is disposable; a stand's worktree is not.

2026-08-10 on council-vm-laptop: a 39 GB disk at 95 %, 2.3 GB free, and a LIVE
task that could not bring its stack up because `neo4j:5-community` had nowhere to
land. The single biggest consumer was the inner docker store of a task that had
finished two days earlier — 15 GB — whose container was still running. Nothing was
wrong with any component: the root reaper correctly refuses a store whose
container exists, and the orphan sweep correctly refuses a stand whose task is
alive in Council. The gap was that **no feedback existed from disk pressure back
to cache**.

The tempting fix — tear the stand down when its task reaches `completed` — is
wrong, and was rejected: nothing in this product decides when a user is finished
with a task, and a user may return to it. `reclaim_stands_without_tasks` already
encodes the right rule (a stand lives while its task row lives; deletion is the
user's explicit signal) and must keep it.

So the axis is not status, it is what the bytes ARE:

* the **worktree** is the work — irreplaceable, lives as long as the task;
* the **container and its inner store** are a CACHE — `ensure_container_for_turn`
  rebuilds it on the next turn, and the images come off the VM's local registry
  mirror rather than the internet.

Dropping the cache of the coldest stand costs a cold start and loses nothing. So
the trigger is pressure, never a calendar: while there is room, every stand keeps
its warm cache.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest
from council_agent.dispatcher import (
    reclaim_cold_stand_caches,
    record_stand_turn,
)

_GIB = 1024**3


class _Dispatcher:
    """The reclaim's collaborators, reduced to what the decision needs."""

    def __init__(
        self,
        *,
        containers: list[str] | None = None,
        in_flight: set[str] | None = None,
        raises: bool = False,
    ) -> None:
        self._containers = containers if containers is not None else []
        self._in_flight = in_flight if in_flight is not None else set()
        self._raises = raises
        self.dropped: list[str] = []

    async def _task_containers_on_host(self) -> list[str]:
        if self._raises:
            msg = "docker is not answering"
            raise RuntimeError(msg)
        return list(self._containers)

    def _turn_in_flight(self, task_id: str) -> bool:
        return task_id in self._in_flight

    async def _drop_task_container(self, task_id: str) -> bool:
        self.dropped.append(task_id)
        return True


def _stand(work_dir: Path, task_id: str, *, age_s: float = 10_000.0) -> Path:
    path = work_dir / f"task-{task_id}"
    path.mkdir(parents=True, exist_ok=True)
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


def _turn(work_dir: Path, task_id: str, *, ago_s: float) -> None:
    record_stand_turn(work_dir, task_id)
    marker = work_dir / ".turns" / task_id
    stamp = time.time() - ago_s
    os.utime(marker, (stamp, stamp))


def _disk(*, total_gib: float, free_gib: float):  # noqa: ANN202 — test seam
    return lambda _p: (int(total_gib * _GIB), int(free_gib * _GIB))


@pytest.mark.asyncio
class TestPressureIsTheOnlyTrigger:
    async def test_a_roomy_disk_reclaims_nothing(self, tmp_path: Path) -> None:
        """While there is room, every stand keeps its warm cache — that is the
        whole point of triggering on pressure instead of on age."""
        _stand(tmp_path, "cold")
        _turn(tmp_path, "cold", ago_s=90 * 86400)
        d = _Dispatcher(containers=["cold"])

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=20),
        )

        assert dropped is None
        assert d.dropped == []

    async def test_the_floor_is_a_fraction_or_an_absolute_whichever_is_larger(
        self, tmp_path: Path,
    ) -> None:
        """A percentage alone is useless on a small disk and wasteful on a huge
        one: 15 % of 39 GB is 5.9 GB, which is under one stack's worth."""
        _stand(tmp_path, "cold")
        _turn(tmp_path, "cold", ago_s=90 * 86400)

        # 20 % free on a 200 GB disk is 40 GB — the fraction says fine, and the
        # absolute floor must not override a genuinely roomy disk.
        d = _Dispatcher(containers=["cold"])
        assert await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=200, free_gib=40),
        ) is None

        # 8 GB free on a 200 GB disk is 4 % — the fraction catches what the
        # absolute floor alone would wave through.
        d = _Dispatcher(containers=["cold"])
        assert await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=200, free_gib=8),
        ) == "cold"


@pytest.mark.asyncio
class TestWhichCacheYields:
    async def test_the_coldest_cache_yields_first(self, tmp_path: Path) -> None:
        for name, ago in (("warm", 3600.0), ("cold", 30 * 86400.0),
                          ("middling", 5 * 86400.0)):
            _stand(tmp_path, name)
            _turn(tmp_path, name, ago_s=ago)
        d = _Dispatcher(containers=["warm", "cold", "middling"])

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=2.3),
        )

        assert dropped == "cold"
        assert d.dropped == ["cold"]

    async def test_only_one_cache_yields_per_pass(self, tmp_path: Path) -> None:
        """The regression guard that matters most.

        The agent CANNOT free these bytes: `/var/lib/sysbox` is root-only, which
        is the entire reason the root reaper exists. `docker rm` only makes the
        store an orphan — the root timer reclaims it on its own next pass. So free
        space does NOT move within this pass, and a loop that re-measured to
        decide whether to continue would find no improvement and drop EVERY
        cache on the box, under the same pressure reading, in one sweep.

        One per pass, re-evaluated 15 minutes later against a disk the root timer
        has had its turn on. Slower to converge, and incapable of a cascade.
        """
        for n in range(6):
            name = f"cold{n}"
            _stand(tmp_path, name)
            _turn(tmp_path, name, ago_s=(30 + n) * 86400.0)
        d = _Dispatcher(containers=[f"cold{n}" for n in range(6)])

        await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=0.5),
        )

        assert len(d.dropped) == 1, (
            "the pass dropped more than one cache — free space cannot improve "
            "within a pass, so this cascades to every stand on the host"
        )

    async def test_a_stand_with_no_marker_falls_back_to_its_directory_age(
        self, tmp_path: Path,
    ) -> None:
        """Stands predating this feature, and stands whose first turn has not run
        yet, have no marker. Treating "no marker" as infinitely idle would reap a
        stand that was cloned a minute ago."""
        _stand(tmp_path, "fresh-clone", age_s=60.0)
        _stand(tmp_path, "ancient", age_s=40 * 86400.0)
        d = _Dispatcher(containers=["fresh-clone", "ancient"])

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=1),
        )

        assert dropped == "ancient"


@pytest.mark.asyncio
class TestWhatIsNeverTouched:
    async def test_a_turn_in_flight_is_never_dropped(self, tmp_path: Path) -> None:
        """Removing the container under a running turn kills the worker
        mid-sentence. Idleness is the whole premise — an in-flight turn refutes
        it however old the marker looks."""
        _stand(tmp_path, "busy")
        _turn(tmp_path, "busy", ago_s=90 * 86400)
        d = _Dispatcher(containers=["busy"], in_flight={"busy"})

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=0.2),
        )

        assert dropped is None
        assert d.dropped == []

    async def test_a_recently_used_cache_is_never_dropped(
        self, tmp_path: Path,
    ) -> None:
        """A user working through a task pauses between turns. Reclaiming in that
        gap would make every pause cost a cold start."""
        _stand(tmp_path, "active")
        _turn(tmp_path, "active", ago_s=120.0)
        d = _Dispatcher(containers=["active"])

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=0.2),
        )

        assert dropped is None

    async def test_a_container_without_a_stand_is_left_to_the_orphan_sweep(
        self, tmp_path: Path,
    ) -> None:
        """One owner per case. A container whose stand is gone belongs to
        `reap_orphan_task_containers`, which removes it unconditionally — pressure
        is irrelevant there and two owners would race."""
        d = _Dispatcher(containers=["no-stand-here"])

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=0.2),
        )

        assert dropped is None
        assert d.dropped == []

    async def test_docker_not_answering_reclaims_nothing(
        self, tmp_path: Path,
    ) -> None:
        """No inventory means no evidence, and a sweep must never take the agent
        down."""
        _stand(tmp_path, "cold")
        _turn(tmp_path, "cold", ago_s=90 * 86400)
        d = _Dispatcher(containers=["cold"], raises=True)

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_disk(total_gib=39, free_gib=0.2),
        )

        assert dropped is None

    async def test_an_unreadable_disk_reclaims_nothing(
        self, tmp_path: Path,
    ) -> None:
        """Failing to measure pressure must not read as pressure."""
        _stand(tmp_path, "cold")
        _turn(tmp_path, "cold", ago_s=90 * 86400)
        d = _Dispatcher(containers=["cold"])

        def _boom(_p: Path) -> tuple[int, int]:
            msg = "statvfs failed"
            raise OSError(msg)

        dropped = await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=_boom,
        )

        assert dropped is None
        assert d.dropped == []


@pytest.mark.asyncio
class TestTheRealDispatcherHonoursTheProtocol:
    """The fakes above prove the DECISION. These prove the real object supplies
    what the decision reads — the seam a fake cannot check."""

    async def test_the_in_flight_guard_reads_the_real_runner_lock(
        self, tmp_path: Path,
    ) -> None:
        """The lock IS the fact, so there is no second bookkeeping to drift. If
        this ever stops being true, the reclaim starts removing containers out
        from under running turns."""
        from council_agent.dispatcher import RpcDispatcher

        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        assert d._turn_in_flight("t1") is False  # noqa: SLF001

        async with d.task_runner_lock("t1"):
            assert d._turn_in_flight("t1") is True  # noqa: SLF001
            assert d._turn_in_flight("other") is False  # noqa: SLF001

        assert d._turn_in_flight("t1") is False  # noqa: SLF001

    async def test_the_sweep_reports_the_cache_job_every_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A job wired in but never mentioned is a job nobody can tell has
        stopped running — the ambiguity the sweep's own docstring exists to
        prevent."""
        from council_agent import dispatcher as disp_mod
        from council_agent import workspace_container as wc
        from council_agent.dispatcher import RpcDispatcher

        seen: list[dict] = []
        stop = asyncio.Event()

        async def _none() -> list[str]:
            stop.set()
            return []

        monkeypatch.setattr(wc, "list_orphan_task_containers", _none)
        monkeypatch.setattr(
            disp_mod.logger, "info",
            lambda *a, **kw: seen.append({"msg": a[0] if a else "", **kw}),
        )
        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await asyncio.wait_for(
            d.run_orphan_sweep(stop_event=stop, interval_s=0.01), timeout=3.0,
        )

        assert any(
            e["msg"] == "orphan stand sweep" and "cache_dropped" in e for e in seen
        ), "the sweep does not report the cache-reclaim job"

    async def test_a_turn_stamps_the_marker_even_without_a_container(
        self, tmp_path: Path,
    ) -> None:
        """Host mode and a task whose clone has not landed yet still count as
        worked-on; recording only on the container path would make them look
        permanently cold and reap them first."""
        from council_agent.dispatcher import RpcDispatcher

        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="host")
        await d.ensure_container_for_turn("t9")

        assert (tmp_path / ".turns" / "t9").is_file()


@pytest.mark.asyncio
class TestTurnMarkersLiveOutsideTheWorktree:
    async def test_the_marker_is_not_written_into_the_stand(
        self, tmp_path: Path,
    ) -> None:
        """The stand IS the worktree, so a marker inside it would show up in
        `git status` and travel through GetDiff into the user's Files pane —
        the same class of leak the deployment-secret work had to fix with
        `.git/info/exclude`. `.condemned` already established the convention:
        agent bookkeeping lives beside the stands, not inside one."""
        stand = _stand(tmp_path, "abc")
        record_stand_turn(tmp_path, "abc")

        assert (tmp_path / ".turns" / "abc").is_file()
        assert list(stand.iterdir()) == []

    async def test_a_malformed_task_id_cannot_aim_the_marker_anywhere(
        self, tmp_path: Path,
    ) -> None:
        """This builds a path from an id that arrives over the wire."""
        for evil in ("..", "../escape", "a/b", ""):
            record_stand_turn(tmp_path, evil)

        turns = tmp_path / ".turns"
        written = sorted(p.name for p in turns.iterdir()) if turns.is_dir() else []
        assert written == [], f"a marker was written for a malformed id: {written}"

    async def test_recording_a_turn_makes_a_cold_cache_warm(
        self, tmp_path: Path,
    ) -> None:
        """The end-to-end property the marker exists for."""
        _stand(tmp_path, "returning")
        _turn(tmp_path, "returning", ago_s=90 * 86400)
        d = _Dispatcher(containers=["returning"])
        pressure = _disk(total_gib=39, free_gib=0.5)

        assert await reclaim_cold_stand_caches(
            d, work_dir=tmp_path, disk_usage=pressure,
        ) == "returning"

        # The user comes back to the task: the next turn records itself.
        record_stand_turn(tmp_path, "returning")
        d2 = _Dispatcher(containers=["returning"])
        assert await reclaim_cold_stand_caches(
            d2, work_dir=tmp_path, disk_usage=pressure,
        ) is None
