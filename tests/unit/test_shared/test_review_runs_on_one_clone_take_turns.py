"""Review runs that share one material root take turns, and a refused write names its own error.

Every knowledge-review slot of a project materialises the SAME root
(`review-material/<project>/<repo>`), and the slots start together: a wait that sent four runs
back for fifteen minutes sends them back at the same second. On 2026-10-13 10:58Z four requests
spent an attempt on "could not point the review material root at …: error: remote origin already
exists". Reproduced with four parallel `git remote set-url` on one repository: 53 of 120 calls
were refused with "could not lock config file .git/config: File exists" — and the fallback
`remote add` then reported "already exists", the one thing that was NOT wrong. A fetch racing
another fetch into the same repository meets `shallow.lock` the same way.

Real git throughout: the shape of every refusal here belongs to git, not to a fixture.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared import review_material
from ai_council_shared.review_material import MATERIAL_LOCK_NAME, ensure_material
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


def _area(tmp_path: Path) -> StagingArea:
    return StagingArea(tmp_path / "volume", REVIEW_MATERIAL_AREA)


def _root(tmp_path: Path) -> Path:
    return _area(tmp_path).path("p", "r")


def _origin(tmp_path: Path, commits: int = 3) -> tuple[Path, list[str]]:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--initial-branch=main")
    shas: list[str] = []
    for i in range(commits):
        (origin / "f.txt").write_text(f"{i}\n")
        _git(origin, "add", "-A")
        _git(origin, "commit", "-m", f"c{i}")
        shas.append(_git(origin, "rev-parse", "HEAD"))
    return origin, shas


def _hold(root: Path) -> int:
    """Take the root's turn the way another run would: an exclusive lock on its own descriptor."""
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / MATERIAL_LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


@pytest.mark.asyncio
class TestRunsOnOneRootTakeTurns:
    async def test_a_run_waits_while_another_holds_the_root(self, tmp_path: Path) -> None:
        """Deterministic: while the root is held nothing is written into it; on release the
        waiting run materialises as usual."""
        origin, shas = _origin(tmp_path)
        root = _root(tmp_path)
        held = _hold(root)
        try:
            run = asyncio.create_task(ensure_material(
                _area(tmp_path), "p", "r", remote=str(origin), wanted=[shas[-1]],
            ))
            await asyncio.sleep(0.6)
            assert not run.done(), "the run went ahead while another run held the root"
            assert not (root / ".git").exists(), (
                "the run wrote into a root another run holds — the race that refused four "
                "requests on 2026-10-13"
            )
        finally:
            os.close(held)
        outcome = await asyncio.wait_for(run, timeout=60)

        assert outcome.unreadable_reason == "", outcome.unreadable_reason
        assert outcome.resolvable == frozenset({shas[-1]})

    async def test_runs_that_start_together_all_reach_their_material(
        self, tmp_path: Path,
    ) -> None:
        """The live shape: four slots of one project start at the same second, on a fresh root
        and then again on the reused one. Before the turn, a share of them failed on a config or
        shallow lock and reported whichever error the fallback met."""
        origin, shas = _origin(tmp_path)
        area = _area(tmp_path)

        for _ in range(3):
            outcomes = await asyncio.gather(*(
                ensure_material(area, "p", "r", remote=str(origin), wanted=[shas[-1]])
                for _ in range(4)
            ))
            reasons = [o.unreadable_reason for o in outcomes if o.unreadable_reason]
            assert reasons == [], reasons
            assert all(o.resolvable == frozenset({shas[-1]}) for o in outcomes)

    async def test_a_run_that_waits_past_its_budget_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        origin, shas = _origin(tmp_path)
        root = _root(tmp_path)
        monkeypatch.setattr(review_material, "REVIEW_MATERIAL_TIMEOUT_SECONDS", 0.3)
        held = _hold(root)
        try:
            outcome = await ensure_material(
                _area(tmp_path), "p", "r", remote=str(origin), wanted=[shas[-1]],
            )
        finally:
            os.close(held)

        assert outcome.resolvable == frozenset()
        assert "another review run" in outcome.unreadable_reason, outcome.unreadable_reason
        assert str(root) in outcome.unreadable_reason


@pytest.mark.asyncio
class TestTheRemoteIsWrittenOnlyWhenItIsWrong:
    async def test_an_origin_that_already_points_at_the_remote_is_not_rewritten(
        self, tmp_path: Path,
    ) -> None:
        """Every run used to rewrite `.git/config` — the write that took the config lock and
        made concurrent runs refuse each other. A root already pointed right is only read."""
        origin, shas = _origin(tmp_path)
        area = _area(tmp_path)
        await ensure_material(area, "p", "r", remote=str(origin), wanted=[shas[-1]])
        config = _root(tmp_path) / ".git" / "config"
        os.utime(config, (1_000_000_000, 1_000_000_000))

        await ensure_material(area, "p", "r", remote=str(origin), wanted=[shas[-1]])

        assert config.stat().st_mtime == 1_000_000_000

    async def test_a_root_pointed_elsewhere_is_repointed(self, tmp_path: Path) -> None:
        origin, shas = _origin(tmp_path)
        root = _root(tmp_path)
        root.mkdir(parents=True)
        _git(root, "init", "--quiet")
        _git(root, "remote", "add", "origin", "file:///nonexistent/old.git")

        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(origin), wanted=[shas[-1]],
        )

        assert outcome.unreadable_reason == "", outcome.unreadable_reason
        assert _git(root, "remote", "get-url", "origin") == str(origin)

    async def test_a_refused_repoint_names_its_own_error(self, tmp_path: Path) -> None:
        """The cause the person reads is the step that failed, not the fallback after it: a
        config git could not lock reads as "could not lock config file", never as "remote origin
        already exists"."""
        origin, shas = _origin(tmp_path)
        root = _root(tmp_path)
        root.mkdir(parents=True)
        _git(root, "init", "--quiet")
        _git(root, "remote", "add", "origin", "file:///nonexistent/old.git")
        (root / ".git" / "config.lock").write_text("")

        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(origin), wanted=[shas[-1]],
        )

        assert "could not lock config file" in outcome.unreadable_reason, outcome.unreadable_reason
        assert "already exists" not in outcome.unreadable_reason
