"""The review clone reaches a commit that no branch of the remote carries (ADR-181).

A pull request opened from a fork has its head in the TARGET repository only under the forge's
own ref (``refs/pull/<n>/head``); no ``refs/heads/*`` reaches it. The review clone used to fetch
the remote's heads and deepen them, so such a head was "not reachable within N commits" however
far it dug — the review of a fork's pull request could never stand up its material.

It now asks the remote for the missing commits themselves. Protocol v2 serves any object the
remote holds ("wants can be anything and are not limited to advertised objects"), which is also
what GitHub and GitLab answer for a merge request's head. Real git over ``file://``.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ai_council_shared.review_material import ensure_material
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,  # noqa: S607
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{name}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"touch {name}")
    return _git(repo, "rev-parse", "HEAD")


def _origin_with_a_fork_pull_request(tmp_path: Path, *, later: int = 3, pr_commits: int = 2) -> dict[str, str]:
    """main a..b; a fork's pull request cut after b, kept ONLY as refs/pull/7/head; main moves on."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "--initial-branch=main")
    _commit(origin, "a.py")
    cut = _commit(origin, "b.py")
    _git(origin, "checkout", "-q", "--detach")
    head = ""
    for i in range(pr_commits):
        head = _commit(origin, f"fork/{i}.py")
    _git(origin, "update-ref", "refs/pull/7/head", head)
    _git(origin, "checkout", "-q", "main")
    for i in range(later):
        _commit(origin, f"other/{i}.py")
    return {
        "remote": f"file://{origin}", "cut": cut, "head": head,
        "base_tip": _git(origin, "rev-parse", "main"),
    }


def _area(tmp_path: Path) -> StagingArea:
    return StagingArea(tmp_path / "volume", REVIEW_MATERIAL_AREA)


async def test_a_head_only_the_forge_ref_reaches_is_resolved(tmp_path: Path) -> None:
    o = _origin_with_a_fork_pull_request(tmp_path)

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
    )

    assert outcome.unreadable_reason == ""
    assert outcome.unresolved_reason == ""
    assert outcome.resolvable == frozenset({o["base_tip"], o["head"]})


async def test_the_fork_point_of_such_a_head_is_found_from_a_one_commit_clone(
    tmp_path: Path,
) -> None:
    """Both sides may need digging: main moved on, and the pull request has history of its own."""
    o = _origin_with_a_fork_pull_request(tmp_path, later=4, pr_commits=3)

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"],
        wanted=[o["base_tip"], o["head"]],
        fork_of=(o["base_tip"], o["head"]),
        initial_depth=1,
    )

    assert outcome.unreadable_reason == ""
    assert outcome.fork is not None
    assert outcome.fork.sha == o["cut"], outcome.fork


async def test_a_commit_the_remote_does_not_hold_is_still_named_unresolved(
    tmp_path: Path,
) -> None:
    """The control: asking by id must not turn a wrong sha into a transport failure or a pass."""
    o = _origin_with_a_fork_pull_request(tmp_path)
    missing = "0123456789abcdef0123456789abcdef01234567"

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"], missing],
        deepen_limit=4,
    )

    assert o["base_tip"] in outcome.resolvable
    assert missing not in outcome.resolvable
    assert missing in outcome.unresolved_reason
