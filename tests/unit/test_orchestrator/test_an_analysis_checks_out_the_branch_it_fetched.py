"""An analysis checks out the tip of the branch it fetched — never whatever ``FETCH_HEAD`` holds.

Production, 2026-09-22 16:21 UTC, project big-crm. The analysis asked for ``acme-develop``
at ``b4d45975`` (that day) and checked out ``d4f44bcf5`` — the tip of a branch named ``#8125``,
committed 2025-03-01. The base graph went back eighteen months and the job was recorded COMPLETED.

``_try_fetch_checkout`` fetched the branch and then ran ``checkout -B <branch> FETCH_HEAD``.
``FETCH_HEAD`` is ONE file per repository, rewritten by every fetch, and the branch mirror
(``refresh_branch_refs``) fetched into the same clone in the same second: the sweep it belongs to
starts when the previous analysis completes — exactly when the next queued analysis starts
preparing its tree. The mirror's ``FETCH_HEAD`` lists every head it fetched, sorted, and the
checkout took its FIRST line: ``#`` sorts before every letter, so the oldest branch of the
repository won. Measured the same way on lu-lu, 2026-09-21: ``master`` was analysed as ``develop``,
the alphabetically first branch of that repository.

Two properties are pinned here, each against a real git and a real clone:

* the commit that gets checked out is the one the fetch brought for THIS branch, whatever
  another fetch writes meanwhile, and a head that is not that commit fails the step with both
  commits named instead of being analysed;
* two writers of one clone — the analysis's clone step and the hourly mirror — take turns, and
  writers of DIFFERENT clones do not wait for each other.
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import subprocess
import time
from pathlib import Path

import pytest
from ai_council_shared.git_branches.runner import SAFE_DIRECTORY_FLAGS
from orchestrator_service.activities import clone_repo as mod
from orchestrator_service.activities.clone_repo import _clone_or_pull, populate_remote_branches

_HERMETIC_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}

PID = "33333333-3333-3333-3333-333333333333"
OTHER_PID = "44444444-4444-4444-4444-444444444444"

#: A branch whose name sorts before every head a real repository is likely to carry — the shape
#: of production's ``#8125``. The first line of a many-head ``FETCH_HEAD`` is this branch.
FIRST_BY_NAME = "#8125"


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


class _Forge:
    """A bare forge with ``main`` and an OLD branch that sorts first by name."""

    def __init__(self, root: Path) -> None:
        self.bare = root / "forge.git"
        self.work = root / "work"
        _git(root, "init", "--bare", "--initial-branch=main", str(self.bare))
        _git(root, "init", "--initial-branch=main", str(self.work))
        _git(self.work, "remote", "add", "origin", str(self.bare))
        (self.work / "a.txt").write_text("first\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", "first")
        _git(self.work, "push", "-q", "origin", "main:refs/heads/main")
        # The old line: branched off, one commit of its own, never merged back.
        _git(self.work, "checkout", "-q", "-b", FIRST_BY_NAME)
        (self.work / "old.txt").write_text("old work\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", "old work")
        _git(self.work, "push", "-q", "origin", f"{FIRST_BY_NAME}:refs/heads/{FIRST_BY_NAME}")
        self.old_tip = _git(self.work, "rev-parse", "HEAD")
        _git(self.work, "checkout", "-q", "main")

    @property
    def url(self) -> str:
        return f"file://{self.bare.resolve()}"

    def advance_main(self, message: str) -> str:
        (self.work / "a.txt").write_text(message + "\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", message)
        _git(self.work, "push", "-q", "origin", "main:refs/heads/main")
        return _git(self.work, "rev-parse", "HEAD")


@pytest.fixture
def forge(tmp_path: Path) -> _Forge:
    return _Forge(tmp_path)


@pytest.fixture
def clones_dir(tmp_path: Path) -> Path:
    d = tmp_path / "clones"
    d.mkdir()
    return d


async def _prepare(clones_dir: Path, forge: _Forge, project_id: str = PID) -> mod.CloneOrPullResult:
    return await _clone_or_pull(
        project_id=project_id, canonical_url=forge.url, branch="main",
        clones_dir=clones_dir, depth=5, subdir="repo",
    )


def _repo(clones_dir: Path, project_id: str = PID) -> Path:
    return clones_dir / project_id / "repo"


def _fetch_every_head(repo: Path) -> list[str]:
    """What the branch mirror does to a clone: a fetch of many heads, which rewrites FETCH_HEAD."""
    _git(
        repo, *SAFE_DIRECTORY_FLAGS, "fetch", "-q", "--no-tags", "origin",
        "+refs/heads/*:refs/remotes/origin/*",
    )
    return (repo / ".git" / "FETCH_HEAD").read_text().splitlines()


@pytest.mark.asyncio
class TestAConcurrentFetchCannotChooseTheCommit:
    async def test_a_fetch_head_rewritten_before_the_checkout_is_not_what_gets_analysed(
        self, forge: _Forge, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = await _prepare(clones_dir, forge)
        assert not first.error, first.error
        repo = _repo(clones_dir)
        new_tip = forge.advance_main("second")

        real = mod._run_subprocess
        interfered: list[str] = []

        async def a_mirror_in_the_same_second(
            args: list[str], *, env: dict[str, str], timeout: float | None = None,
        ) -> tuple[int, str]:
            # Exactly where production's mirror landed: after this clone step fetched its
            # branch and before it checked out.
            if "checkout" in args and not interfered:
                interfered.extend(_fetch_every_head(repo))
            return await real(args, env=env, timeout=timeout)

        monkeypatch.setattr(mod, "_run_subprocess", a_mirror_in_the_same_second)
        second = await _prepare(clones_dir, forge)

        # Positive control: the interference happened, and it put the old branch first — the
        # state in which the defect was measured. Without this line a clean pass proves nothing.
        assert interfered, "the concurrent fetch never ran — the test did not reproduce the race"
        assert interfered[0].startswith(forge.old_tip), interfered[0]
        assert second.error == "", second.error
        assert second.head_sha == new_tip
        assert _git(repo, "rev-parse", "HEAD") == new_tip
        assert _git(repo, "rev-parse", "refs/heads/main") == new_tip

    async def test_a_tag_named_like_the_branch_does_not_take_the_checkout(
        self, forge: _Forge, clones_dir: Path, tmp_path: Path,
    ) -> None:
        """The same wrong commit, reached with no race at all — the input the release gate plants.

        ``git fetch origin main`` resolves the SHORT name against the remote's refs by git's own
        precedence, and ``refs/tags/main`` comes before ``refs/heads/main``: the old code fetched
        the TAG into ``FETCH_HEAD`` and checked it out as the branch. A fresh ``clone -b main`` is
        not fooled, so it is the second analysis of a project — the fetch path — that decides.
        Deterministic where the race is not, which is why smoke leg 17c
        (``scripts/internal/branch-analysis-leg.sh``) runs a real analysis on exactly this.
        """
        # A tag named like the branch, on a commit the branch never contained.
        _git(forge.work, "push", "-q", "origin", f"{forge.old_tip}:refs/tags/main")

        first = await _prepare(clones_dir, forge)
        assert first.error == "", first.error
        new_tip = forge.advance_main("second")

        # Positive control: on this input the SHORT-name fetch really does bring the tag. Without
        # it a green run could mean the tag was never visible to a fetch at all.
        scratch = tmp_path / "scratch"
        _git(tmp_path, "clone", "-q", "--branch", "main", forge.url, str(scratch))
        _git(scratch, "fetch", "-q", "origin", "main")
        fetched = (scratch / ".git" / "FETCH_HEAD").read_text()
        assert fetched.startswith(forge.old_tip), fetched

        second = await _prepare(clones_dir, forge)
        assert second.error == "", second.error
        assert second.head_sha == new_tip
        assert _git(_repo(clones_dir), "rev-parse", "HEAD") == new_tip

    async def test_a_head_that_is_not_the_fetched_tip_fails_the_step_naming_both_commits(
        self, forge: _Forge, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _prepare(clones_dir, forge)
        repo = _repo(clones_dir)
        new_tip = forge.advance_main("second")

        real = mod._run_subprocess

        async def something_moves_the_head_afterwards(
            args: list[str], *, env: dict[str, str], timeout: float | None = None,
        ) -> tuple[int, str]:
            rc, err = await real(args, env=env, timeout=timeout)
            if "checkout" in args:
                _git(repo, "checkout", "-q", "--detach", forge.old_tip)
            return rc, err

        monkeypatch.setattr(mod, "_run_subprocess", something_moves_the_head_afterwards)
        result = await _prepare(clones_dir, forge)

        # Never analysed: an analysis of the wrong tree is recorded as a success, which is the
        # one outcome worse than a failure.
        assert result.head_sha == ""
        assert new_tip in result.error
        assert forge.old_tip in result.error


@pytest.mark.asyncio
class TestOneWriterPerClone:
    async def test_the_analysis_clone_step_and_the_mirror_take_turns(
        self, forge: _Forge, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _prepare(clones_dir, forge)
        repo = _repo(clones_dir)
        forge.advance_main("second")

        who: contextvars.ContextVar[str] = contextvars.ContextVar("who", default="")
        spans: list[tuple[str, float, float]] = []
        real = mod._run_git_process

        async def recorded(args: list[str], **kwargs: object) -> tuple[int, str, str]:
            start = time.monotonic()
            # Widen every git so two unserialised writers are certain to overlap.
            await asyncio.sleep(0.05)
            out = await real(args, **kwargs)  # type: ignore[arg-type]
            spans.append((who.get(), start, time.monotonic()))
            return out

        monkeypatch.setattr(mod, "_run_git_process", recorded)

        async def as_(name: str, work: object) -> None:
            who.set(name)
            await work  # type: ignore[misc]

        await asyncio.gather(
            as_("analysis", _prepare(clones_dir, forge)),
            as_("mirror", populate_remote_branches(
                repo, git_username="", git_token="", depth=5,
            )),
        )

        windows = {
            name: (min(s for n, s, _ in spans if n == name), max(e for n, _, e in spans if n == name))
            for name in ("analysis", "mirror")
        }
        (a_start, a_end), (m_start, m_end) = windows["analysis"], windows["mirror"]
        assert a_end <= m_start or m_end <= a_start, (
            f"two writers of one clone interleaved: analysis {windows['analysis']}, "
            f"mirror {windows['mirror']}"
        )

    async def test_writers_of_different_clones_do_not_wait_for_each_other(
        self, forge: _Forge, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control: the lock belongs to ONE clone. A process-wide lock would pass the test above
        and serialise every project's analysis behind every other's mirror."""
        await _prepare(clones_dir, forge, PID)
        await _prepare(clones_dir, forge, OTHER_PID)

        who: contextvars.ContextVar[str] = contextvars.ContextVar("who", default="")
        spans: list[tuple[str, float, float]] = []
        real = mod._run_git_process

        async def recorded(args: list[str], **kwargs: object) -> tuple[int, str, str]:
            start = time.monotonic()
            await asyncio.sleep(0.05)
            out = await real(args, **kwargs)  # type: ignore[arg-type]
            spans.append((who.get(), start, time.monotonic()))
            return out

        monkeypatch.setattr(mod, "_run_git_process", recorded)

        async def as_(name: str, work: object) -> None:
            who.set(name)
            await work  # type: ignore[misc]

        await asyncio.gather(
            as_("one", populate_remote_branches(
                _repo(clones_dir, PID), git_username="", git_token="", depth=5,
            )),
            as_("other", populate_remote_branches(
                _repo(clones_dir, OTHER_PID), git_username="", git_token="", depth=5,
            )),
        )

        one = [(s, e) for n, s, e in spans if n == "one"]
        other = [(s, e) for n, s, e in spans if n == "other"]
        overlapped = any(s1 < e2 and s2 < e1 for s1, e1 in one for s2, e2 in other)
        assert overlapped, "writers of two different clones were serialised"
