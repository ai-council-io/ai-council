"""git's automatic maintenance never runs in the background of a Council clone (ADR-181).

A fetch that writes objects starts `git maintenance run --auto` (on older gits `gc --auto`), and
starts it DETACHED: it outlives the fetch, and with it the clone's lock (`clone_writer`). Detached,
it rewrites `.git/shallow` while the next fetch of the same pass is running, and that fetch dies with
`fatal: shallow file has changed since we read it`. Measured live on keycloak's clone, 2026-09-28:
the merge-request mirror fetched two batches of fifty and lost the third that way, and the error
reached the branch pass's journal. Reproduced on real git with a control: six batches into a clone
whose maintenance runs after every fetch — two failed plain, none with background maintenance off.

So every git Council starts carries `NO_BACKGROUND_MAINTENANCE_FLAGS`, and maintenance runs where
the lock is held and the allowance is known: `clone_repo.maintain_clone`, at the end of a refresh.

What these tests cannot show: that no OTHER process — a person's shell, a host tool — maintains the
clone behind Council's back. Nothing but Council writes there by design (ADR-046); this holds that
Council itself does not.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.runner import NO_BACKGROUND_MAINTENANCE_FLAGS, spawn_git
from orchestrator_service.activities import clone_repo as mod
from orchestrator_service.activities.clone_repo import maintain_clone

from tests.unit.test_orchestrator.test_the_branch_mirror_keeps_the_progress_it_makes import (
    _git,
    _Upstream,
    clone,  # noqa: F401 — fixture
    upstream,  # noqa: F401 — fixture
)
from tests.unit.test_orchestrator.test_the_heads_of_merge_requests_from_forks_are_mirrored import (
    _fork_heads_by_fast_import,
    _lines,
    _mirror,
)


def _maintains_after_every_fetch(repo: Path) -> Path:
    """The clone's own config makes git maintain after EVERY fetch, and a `pre-auto-gc` hook
    records each time it tries. Returns the record.

    Why a hook and not the race itself: the race needs a repack slow enough to overlap the next
    fetch, and on a test-sized clone it almost never does — a test waiting for it passed on the
    broken code three runs out of three. The hook is deterministic: git runs it synchronously,
    inside the fetch, exactly when it has decided to maintain — and it exits non-zero, so the
    gc it announces never runs. Every fetch keeps its pack (`fetch.unpackLimit=1`) and two packs
    are past the limit, so each fetch reaches that decision unless maintenance is switched off.
    """
    _git(repo, "config", "fetch.unpackLimit", "1")
    _git(repo, "config", "gc.auto", "1")
    _git(repo, "config", "gc.autoPackLimit", "1")
    record = repo / ".git" / "maintenance-attempts"
    hook = repo / ".git" / "hooks" / "pre-auto-gc"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho attempted >> '{record}'\nexit 1\n")
    hook.chmod(0o755)
    return record


class TestTheMirrorsFetchesLeaveNothingRunning:
    @pytest.mark.asyncio
    async def test_no_fetch_of_the_mirror_starts_git_maintenance(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    ) -> None:
        attempts = _maintains_after_every_fetch(clone)
        heads = _fork_heads_by_fast_import(upstream, 100)
        monkeypatch.setattr(mod, "_MERGE_REQUEST_BATCH_REFS", 25)

        outcome = await _mirror(clone, heads)

        assert outcome.failures == [], outcome.summary()
        assert len(_lines(clone)) == 100
        assert not attempts.exists(), (
            f"git set out to maintain the clone {attempts.read_text().count('attempted')} "
            f"time(s) during the mirror — detached, that maintenance outlives the clone's lock"
        )

    @pytest.mark.asyncio
    async def test_the_probe_sees_maintenance_when_it_is_on(
        self, upstream: _Upstream, clone: Path,  # noqa: F811
    ) -> None:
        """The control: the same fetch without the flags does set out to maintain."""
        attempts = _maintains_after_every_fetch(clone)
        _fork_heads_by_fast_import(upstream, 3)

        _git(clone, "fetch", "-q", "--depth=1", "origin", "+refs/pull/*:refs/council/probe/*")

        assert attempts.exists()

    def test_the_orchestrators_remote_git_carries_the_flags(self) -> None:
        argv = mod._git_argv(["fetch", "origin"], git_username="", git_token="")

        joined = " ".join(argv)
        assert "maintenance.auto=false" in joined and "gc.auto=0" in joined
        assert argv.index("fetch") > argv.index("maintenance.auto=false"), "flags go before the verb"

    @pytest.mark.asyncio
    async def test_every_shared_git_process_carries_the_flags(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen: list[tuple[str, ...]] = []

        async def _record(*argv: str, **_kw: object) -> object:
            seen.append(argv)
            raise OSError("recorded, not run")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", _record)
        with pytest.raises(OSError):
            await spawn_git("fetch", "origin")

        [argv] = seen
        flags = list(NO_BACKGROUND_MAINTENANCE_FLAGS)
        assert any(
            list(argv[i:i + len(flags)]) == flags for i in range(len(argv))
        ), f"{argv} does not carry {flags}"
        assert argv.index("fetch") > argv.index("gc.auto=0"), "flags go before the verb"


@pytest.mark.asyncio
class TestMaintenanceRunsUnderTheLock:
    async def test_it_repacks_what_the_fetches_left_behind(
        self, upstream: _Upstream, clone: Path,  # noqa: F811
    ) -> None:
        # Each fetch keeps its own pack (`fetch.unpackLimit=1`), and more than one pack is past
        # the threshold (`gc.autoPackLimit=1`): the input where `gc --auto` must do work. Loose
        # objects would not do — git ESTIMATES them from one fan-out directory, and a small
        # fixture leaves that directory empty.
        _git(clone, "config", "fetch.unpackLimit", "1")
        for n in range(3):
            upstream.commit(f"feat/{n}", f"work {n}")
            _git(clone, "fetch", "-q", "origin", f"+refs/heads/feat/{n}:refs/remotes/origin/feat/{n}")
        _git(clone, "config", "gc.autoPackLimit", "1")
        packs_before = _packs(clone)
        assert packs_before > 1, "the control: the fixture leaves packs to consolidate"

        why = await maintain_clone(clone)

        assert why == ""
        assert _packs(clone) < packs_before

    async def test_it_is_not_started_without_the_allowance_to_finish(
        self, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    ) -> None:
        monkeypatch.setattr(mod, "remaining", lambda: 5.0)

        async def _must_not_run(*_a: object, **_kw: object) -> tuple[int, str]:
            raise AssertionError("a maintenance stopped half-way is debris")

        monkeypatch.setattr(mod, "_run_subprocess", _must_not_run)

        why = await maintain_clone(clone)

        assert "allowance" in why

    async def test_it_waits_for_the_clones_writer(
        self, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    ) -> None:
        monkeypatch.setattr(mod, "_MIRROR_WRITER_WAIT_S", 0.2)
        async with mod.clone_writer(clone):
            why = await maintain_clone(clone)

        assert "writer" in why or "held" in why, why


def _packs(repo: Path) -> int:
    out = subprocess.run(
        ["git", "-C", str(repo), "count-objects", "-v"], capture_output=True, text=True,
        check=True,
    ).stdout
    return int(next(line for line in out.splitlines() if line.startswith("packs:")).split()[1])
