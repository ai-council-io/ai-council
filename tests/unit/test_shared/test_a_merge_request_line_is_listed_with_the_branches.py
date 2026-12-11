"""`list_branches` reports the merge-request lines the branch mirror keeps, beside the branches.

The branch sweep writes whatever `list_branches` reports and the overlay planner finds a line's
head there, so a merge request from a fork becomes a line of the graph exactly when its head is
in the clone under ``refs/council/merge-requests/`` (ADR-181). Real git, because every claim here
is about which refs git reports.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import list_branches
from ai_council_shared.merge_request_lines import local_ref_of


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(repo: Path, message: str) -> str:
    (repo / "f.txt").write_text(message)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "T")
    return r


def _fork_head(repo: Path, message: str) -> str:
    """A commit on no branch of this repository — what a fork's pull request head is here."""
    _git(repo, "checkout", "-q", "--detach")
    sha = _commit(repo, message)
    _git(repo, "checkout", "-q", "main")
    return sha


async def test_a_merge_request_line_is_reported_with_its_number(repo: Path) -> None:
    main = _commit(repo, "one")
    head = _fork_head(repo, "the fork's work")
    _git(repo, "update-ref", local_ref_of("pull/7"), head)

    refs = {ref.name: ref for ref in (await list_branches(repo)).refs}

    assert refs["pull/7"].tip_sha == head
    assert refs["pull/7"].merge_request == 7
    assert refs["main"].tip_sha == main
    assert refs["main"].merge_request == 0


async def test_a_merge_request_line_carries_its_tip_date_like_a_branch(repo: Path) -> None:
    """The date decides the activity window; a line without it would read as never touched."""
    _commit(repo, "one")
    _git(repo, "update-ref", local_ref_of("merge-requests/9"), _fork_head(repo, "work"))

    [line] = [r for r in (await list_branches(repo)).refs if r.name == "merge-requests/9"]

    assert line.tip_committed_at.endswith("Z")


async def test_a_real_branch_wins_over_a_merge_request_line_of_the_same_name(repo: Path) -> None:
    """A branch literally called `pull/7` is the repository's own; the line steps aside."""
    _commit(repo, "one")
    _git(repo, "branch", "pull/7")
    branch_tip = _git(repo, "rev-parse", "pull/7")
    _git(repo, "update-ref", local_ref_of("pull/7"), _fork_head(repo, "the fork's work"))

    named = [r for r in (await list_branches(repo)).refs if r.name == "pull/7"]

    assert len(named) == 1
    assert named[0].tip_sha == branch_tip
    assert named[0].merge_request == 0


async def test_a_ref_in_the_namespace_that_is_not_a_merge_request_line_is_left_out(
    repo: Path,
) -> None:
    _commit(repo, "one")
    _git(repo, "update-ref", "refs/council/merge-requests/feat/x", _fork_head(repo, "stray"))

    names = [r.name for r in (await list_branches(repo)).refs]

    assert names == ["main"]
