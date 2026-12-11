"""The branch sweep's silence does not grow with the number of branches (ADR-168).

## What production showed (2026-09-25, read-only)

``sync_project_branches`` for ``big-crm`` died with "activity Heartbeat timeout" on 72 of 76
passes in three days, ``huge-crm`` on 63 of 73, ``northwind`` on 57 of 72. The last heartbeat before each
kill named ONE step: ``content merges: 1 of 239 targets (acme-develop)``. That target was checked
against all 939 branches, two git processes each, with no beat in between — a stretch whose
length was the number of branches times the cost of their shared history, and which passed the
600-second window on every pass.

## The property, and why it is stated this way

Not "the pass beats often": a beat per target already looked like that, and the gate that pinned
it (``TestTheMergePassesAnnounceEveryTarget``) faked the check as one call per target, so the
silence inside a target was invisible to it. Stated as what it IS: **the number of git processes
between two heartbeats is bounded by a constant — it does not grow with the number of branches.**
Measured on real git, at two repository sizes, with ``spawn_git`` — through which every git
process of the sweep starts — counted.

One ranking stays the unit ADR-136 beats around, so ``rank_parent`` is the one thing answered
without git here (``tests.unit.test_orchestrator.branch_sweep_repo``).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.git_branches.runner import spawn_git
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import RepoToSync
from temporalio.testing import ActivityEnvironment

from tests.git_branches_modules import patch_everywhere
from tests.unit.test_orchestrator.branch_sweep_repo import (
    PID,
    REPO,
    SweepGraph,
    build,
    sweeping,
    vanish,
)


def _longest_silence(events: list[str]) -> int:
    longest = current = 0
    for event in events:
        if event == "beat":
            current = 0
            continue
        current += 1
        longest = max(longest, current)
    return longest


async def _sweep_and_listen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, branches: int, vanished: int,
) -> list[str]:
    clones = tmp_path / f"clones-{branches}"
    repo = clones / PID / "r"
    build(repo, branches=branches)
    # Half merged before they went, half abandoned: the rescue asks ancestry alone about the
    # first and goes on to content for the rest, and a beat missing from either road must show.
    graph = SweepGraph(vanish(repo, vanished, merged=vanished // 2))
    events: list[str] = []
    real_spawn = spawn_git

    async def _counting(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
        events.append("git")
        return await real_spawn(*args, **kwargs)

    env = ActivityEnvironment()
    env.on_heartbeat = lambda *_details: events.append("beat")
    # Undone before the next measurement. Left in place, the second measurement's counter wraps
    # the first one's and every process is counted in both lists — the small repository then
    # "did more git work" than the large one, which is how this was found.
    with monkeypatch.context() as counted, sweeping(graph, clones):
        patch_everywhere(counted, "spawn_git", _counting)
        await env.run(
            mod.sync_project_branches,
            PID, [RepoToSync(name="r", repo_id=REPO, default_branch="main")], None, "",
        )
    assert graph.additive(), "control: the content pass ran and found the squashed branch"
    return events


@pytest.mark.asyncio
class TestTheSweepIsNeverSilentForLong:
    async def test_the_silence_between_beats_does_not_grow_with_the_branches(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        small = await _sweep_and_listen(tmp_path, monkeypatch, branches=4, vanished=2)
        large = await _sweep_and_listen(tmp_path, monkeypatch, branches=16, vanished=6)

        assert large.count("git") > 3 * small.count("git") / 2, (
            "control: the larger repository made the sweep do more git work"
        )
        assert _longest_silence(large) <= _longest_silence(small), (
            f"silence grew with the branches: {_longest_silence(small)} git processes between "
            f"beats at 4 branches, {_longest_silence(large)} at 16"
        )

    async def test_the_longest_silence_is_a_handful_of_processes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The comparison above holds for a constant that is merely large; this names the size.
        The longest stretch is reading the repository before the first question: listing the
        refs, the checked-out branch, the reachability index and the clone's depth."""
        events = await _sweep_and_listen(tmp_path, monkeypatch, branches=8, vanished=3)

        assert _longest_silence(events) <= 8, (  # noqa: PLR2004 — the handful, named
            f"{_longest_silence(events)} git processes ran between two heartbeats"
        )


class _SlowGraph(SweepGraph):
    """graph-service under load: every branch write answers, but late."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay

    async def sync_branches(self, req: Any) -> Any:  # noqa: ANN401
        await asyncio.sleep(self.delay)
        return await super().sync_branches(req)


@pytest.mark.asyncio
class TestAGraphWriteIsBeatenThrough:
    """A write is one unit of the pass, but its length is graph-service's, not the pass's.

    Measured on the stand 2026-09-25: with an analysis of the same project keeping graph-service at
    100 % CPU, huge-crm's 2 599-branch write and big-crm's 946-branch write each waited minutes for an
    answer — and the pass before them, whose one write carried 101 971 merges, died of silence
    ("went silent for 10 minutes while on git merges: 945 of 945") while graph-service was still
    working on it. A pass that is WAITING is alive: it says so while it waits, and the RPC's own
    deadline, not the heartbeat window, bounds the wait.
    """

    async def test_a_slow_graph_write_does_not_silence_the_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clones = tmp_path / "clones"
        build(clones / PID / "r", branches=2)
        graph = _SlowGraph(delay=0.3)
        beats: list[str] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *details: beats.append(str(details[0]) if details else "")
        monkeypatch.setattr(mod, "BEAT_WHILE_WAITING_S", 0.05)

        with sweeping(graph, clones):
            await env.run(
                mod.sync_project_branches,
                PID, [RepoToSync(name="r", repo_id=REPO, default_branch="main")], None, "",
            )

        waiting = [beat for beat in beats if "waiting" in beat]
        assert len(waiting) >= 3, beats  # noqa: PLR2004 — 0.3 s at 0.05 s a beat, with slack
        assert all("r:" in beat for beat in waiting), waiting
