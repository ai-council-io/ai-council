"""A branch review covers the branch's OWN change, measured from where it left its base.

Production, 2026-09-25 (``knowledge/note/051d7b472a7d44108d09078435d2c47b``): the review of
PROJ-10387 compared the branch's tip with the TIP of acme-develop, which had moved on by 72 commits
since the branch was cut. ``git diff base..head`` compares two trees, so every file those 72
commits touched came back as the branch's change with its sign reversed — 270 files, where the
merge request had 24. Every fixture before this one kept the base still after the cut, and on
such a history "diff against the tip" and "diff from the fork point" are the same answer: the
broken version could not answer wrongly.

So every repository here moves its base AFTER the branch is cut, and each case asserts on the
FILES the change is made of — the thing a reviewer is shown — not on a sha alone.

Real git throughout: every claim is about what git reports about a history.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.changes import changed_files
from ai_council_shared.git_branches.fork_point import review_fork_point


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _init(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    return repo


def _commit(repo: Path, name: str, text: str | None = None) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text is not None else f"{name}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"touch {name}")
    return _git(repo, "rev-parse", "HEAD")


def _tip(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", ref)


async def _files(repo: Path, base: str, head: str) -> set[str]:
    answer = await changed_files(repo, base=base, head=head)
    assert not answer.unreadable_reason, answer.unreadable_reason
    return {f.path for f in answer.files}


def _cut_branch_then_move_the_base(tmp_path: Path) -> Path:
    """develop: a, b | task (cut after b): t1, t2 | develop moves on: c, d."""
    repo = _init(tmp_path / "repo")
    _commit(repo, "a.py")
    _commit(repo, "b.py")
    _git(repo, "checkout", "-q", "-b", "task")
    _commit(repo, "task/one.py")
    _commit(repo, "task/two.py")
    _git(repo, "checkout", "-q", "develop")
    _commit(repo, "other/c.py")
    _commit(repo, "other/d.py")
    return repo


class TestAnUnmergedBranch:
    async def test_the_change_is_the_branch_own_files_when_the_base_moved_on(
        self, tmp_path: Path,
    ) -> None:
        repo = _cut_branch_then_move_the_base(tmp_path)
        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.reason == ""
        assert fork.merged_at == ""
        assert await _files(repo, fork.sha, _tip(repo, "task")) == {
            "task/one.py", "task/two.py",
        }

    async def test_control_the_tip_of_the_base_carries_other_peoples_work(
        self, tmp_path: Path,
    ) -> None:
        # The shape production measured: against the TIP, the two commits develop
        # gained after the cut arrive as this branch's change. Without this arm the
        # case above could not tell the fork point from the tip.
        repo = _cut_branch_then_move_the_base(tmp_path)
        against_tip = await _files(repo, _tip(repo, "develop"), _tip(repo, "task"))
        assert {"other/c.py", "other/d.py"} <= against_tip


class TestABranchMergedWithAMergeCommit:
    async def test_the_change_is_what_its_merge_request_carried(
        self, tmp_path: Path,
    ) -> None:
        repo = _cut_branch_then_move_the_base(tmp_path)
        _git(repo, "merge", "-q", "--no-ff", "-m", "Merge branch 'task' into 'develop'", "task")
        merge = _tip(repo, "develop")
        _commit(repo, "later/e.py")  # develop keeps moving after the merge

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.reason == ""
        assert fork.merged_at == merge
        assert await _files(repo, fork.sha, _tip(repo, "task")) == {
            "task/one.py", "task/two.py",
        }

    async def test_control_merge_base_with_the_tip_is_the_branch_itself(
        self, tmp_path: Path,
    ) -> None:
        # Why a merged branch needs its own rule: once the base holds the whole
        # branch, the ordinary merge-base IS the branch tip and the change reads empty.
        repo = _cut_branch_then_move_the_base(tmp_path)
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge task", "task")
        naive = _git(repo, "merge-base", "develop", "task")
        assert naive == _tip(repo, "task")

    async def test_a_branch_merged_twice_is_reviewed_since_its_previous_merge(
        self, tmp_path: Path,
    ) -> None:
        repo = _cut_branch_then_move_the_base(tmp_path)
        _git(repo, "merge", "-q", "--no-ff", "-m", "first merge", "task")
        _git(repo, "checkout", "-q", "task")
        _commit(repo, "task/three.py")
        _git(repo, "checkout", "-q", "develop")
        _commit(repo, "other/f.py")
        _git(repo, "merge", "-q", "--no-ff", "-m", "second merge", "task")
        second = _tip(repo, "develop")

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.reason == ""
        assert fork.merged_at == second
        assert await _files(repo, fork.sha, _tip(repo, "task")) == {"task/three.py"}


class TestOtherShapesOfHistory:
    async def test_a_squash_merged_branch_is_still_its_own_change(
        self, tmp_path: Path,
    ) -> None:
        repo = _cut_branch_then_move_the_base(tmp_path)
        _git(repo, "merge", "-q", "--squash", "task")
        _git(repo, "commit", "-q", "-m", "squash task")

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.reason == ""
        assert fork.merged_at == ""
        assert await _files(repo, fork.sha, _tip(repo, "task")) == {
            "task/one.py", "task/two.py",
        }

    async def test_a_base_merged_into_the_branch_is_not_the_branch_change(
        self, tmp_path: Path,
    ) -> None:
        repo = _cut_branch_then_move_the_base(tmp_path)
        _git(repo, "checkout", "-q", "task")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge develop into task", "develop")
        _commit(repo, "task/three.py")
        _git(repo, "checkout", "-q", "develop")
        _commit(repo, "other/g.py")

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.reason == ""
        files = await _files(repo, fork.sha, _tip(repo, "task"))
        assert files == {"task/one.py", "task/two.py", "task/three.py"}

    async def test_a_fast_forwarded_branch_is_refused_by_name(
        self, tmp_path: Path,
    ) -> None:
        repo = _init(tmp_path / "repo")
        _commit(repo, "a.py")
        _git(repo, "checkout", "-q", "-b", "task")
        _commit(repo, "task/one.py")
        _git(repo, "checkout", "-q", "develop")
        _git(repo, "merge", "-q", "--ff-only", "task")
        _commit(repo, "later/b.py")

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.sha == ""
        assert "fast-forward" in fork.reason
        assert not fork.needs_history

    async def test_a_branch_standing_on_its_base_has_no_change_of_its_own(
        self, tmp_path: Path,
    ) -> None:
        repo = _init(tmp_path / "repo")
        _commit(repo, "a.py")
        _git(repo, "branch", "task")

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "task"),
        )
        assert fork.sha == ""
        assert "no change of its own" in fork.reason

    async def test_unrelated_histories_are_a_reason(self, tmp_path: Path) -> None:
        repo = _init(tmp_path / "repo")
        _commit(repo, "a.py")
        _git(repo, "checkout", "-q", "--orphan", "stray")
        _git(repo, "rm", "-q", "-rf", ".")
        _commit(repo, "stray.py")

        fork = await review_fork_point(
            repo, base_tip=_tip(repo, "develop"), head=_tip(repo, "stray"),
        )
        assert fork.sha == ""
        assert fork.reason
        assert not fork.needs_history


class TestAShallowClone:
    async def test_a_history_cut_above_the_fork_asks_for_depth_rather_than_guessing(
        self, tmp_path: Path,
    ) -> None:
        origin = _cut_branch_then_move_the_base(tmp_path)
        clone = tmp_path / "clone"
        subprocess.run(  # noqa: S603
            ["git", "clone", "-q", "--no-single-branch", "--depth", "1",  # noqa: S607
             f"file://{origin}", str(clone)],
            check=True, capture_output=True,
        )
        base_tip = _tip(clone, "origin/develop")
        head = _tip(clone, "origin/task")

        shallow = await review_fork_point(clone, base_tip=base_tip, head=head)
        assert shallow.needs_history
        assert shallow.sha == ""

        _git(clone, "fetch", "-q", "--unshallow", "origin")
        deep = await review_fork_point(clone, base_tip=base_tip, head=head)
        assert deep.reason == ""
        assert await _files(clone, deep.sha, head) == {"task/one.py", "task/two.py"}


@pytest.mark.parametrize("missing", ["base_tip", "head"])
async def test_an_empty_end_is_a_reason_not_a_range(tmp_path: Path, missing: str) -> None:
    repo = _cut_branch_then_move_the_base(tmp_path)
    ends = {"base_tip": _tip(repo, "develop"), "head": _tip(repo, "task")}
    ends[missing] = ""
    fork = await review_fork_point(repo, **ends)
    assert fork.sha == ""
    assert fork.reason
