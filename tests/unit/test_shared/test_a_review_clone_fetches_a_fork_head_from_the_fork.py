"""The review clone fetches a merge request's head from its fork when the target never held it.

Bitbucket keeps no documented ref for a pull request's head in the repository it targets
(ADR-213): on Cloud a fork's commits live in the fork alone, so no fetch of the target — by name,
by depth, or by id — ever reaches them, and the review of such a pull request could never stand
its material up. The review clone now asks the fork for what the target did not serve, with the
target's credential, and only on the target's own host.

Every network command also pins the URLs it may touch against an ambient ``insteadOf`` (ADR-025):
naming ``origin`` is no immunity, because git rewrites the URL the name resolves to.

Real git over ``file://``.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared import review_material as mod
from ai_council_shared.review_material import MaterialAccess, ensure_material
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


def _target_and_fork(tmp_path: Path, *, later: int = 3, pr_commits: int = 2) -> dict[str, str]:
    """main a..b in the target; a fork cut after b with a branch of its own; main moves on."""
    target = tmp_path / "target"
    target.mkdir()
    _git(target, "init", "-q", "--initial-branch=main")
    _commit(target, "a.py")
    cut = _commit(target, "b.py")
    fork = tmp_path / "fork"
    _git(tmp_path, "clone", "-q", str(target), str(fork))
    _git(fork, "checkout", "-q", "-b", "feature")
    head = ""
    for i in range(pr_commits):
        head = _commit(fork, f"fork/{i}.py")
    for i in range(later):
        _commit(target, f"other/{i}.py")
    return {
        "remote": f"file://{target}", "fork": f"file://{fork}", "cut": cut, "head": head,
        "base_tip": _git(target, "rev-parse", "main"),
    }


def _area(tmp_path: Path) -> StagingArea:
    return StagingArea(tmp_path / "volume", REVIEW_MATERIAL_AREA)


def _git_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Every git argv the review clone starts, recorded and then run for real."""
    calls: list[tuple[str, ...]] = []
    spawn = mod.spawn_git

    async def _recording(*args: str, **kw: object):  # noqa: ANN202 — the spawner's own type
        calls.append(args)
        return await spawn(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(mod, "spawn_git", _recording)
    return calls


async def test_the_target_alone_never_reaches_a_fork_s_head(tmp_path: Path) -> None:
    """The control: what Cloud is — the fork's commits are not in the target at all."""
    o = _target_and_fork(tmp_path)

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
        deepen_limit=8,
    )

    assert o["head"] not in outcome.resolvable
    assert o["head"] in outcome.unresolved_reason


async def test_the_head_and_where_it_left_the_base_come_from_the_fork(tmp_path: Path) -> None:
    o = _target_and_fork(tmp_path, later=4, pr_commits=3)

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
        access=MaterialAccess(head_remote=o["fork"]),
        fork_of=(o["base_tip"], o["head"]), initial_depth=1,
    )

    assert (outcome.unreadable_reason, outcome.unresolved_reason) == ("", "")
    assert outcome.resolvable == frozenset({o["base_tip"], o["head"]})
    assert outcome.fork is not None
    assert outcome.fork.sha == o["cut"], outcome.fork


async def test_a_head_the_target_serves_is_never_asked_of_the_fork(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fork is asked only for what the target did not serve."""
    o = _target_and_fork(tmp_path)
    calls = _git_calls(monkeypatch)

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"]],
        access=MaterialAccess(head_remote=o["fork"]),
    )

    assert outcome.resolvable == frozenset({o["base_tip"]})
    assert not any(o["fork"] in args and "fetch" in args for args in calls)


async def test_a_fork_on_another_host_is_never_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The credential is the target's: sent to another host it would be handed to whoever
    answers there."""
    o = _target_and_fork(tmp_path)
    elsewhere = "https://elsewhere.example.test/alice/widgets.git"
    calls = _git_calls(monkeypatch)

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
        access=MaterialAccess(head_remote=elsewhere), deepen_limit=8,
    )

    assert o["head"] not in outcome.resolvable
    assert not any(elsewhere in arg for args in calls for arg in args)


async def test_every_url_is_pinned_against_an_ambient_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operator's ``insteadOf`` rewrites every ``file://`` URL under this test's directory to
    a place that does not exist: unpinned, both the target and the fork are unreachable."""
    o = _target_and_fork(tmp_path, later=4, pr_commits=3)
    gitconfig = tmp_path / "ambient.gitconfig"
    gitconfig.write_text(f'[url "file:///nowhere/"]\n\tinsteadOf = file://{tmp_path}/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))

    outcome = await ensure_material(
        _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
        access=MaterialAccess(head_remote=o["fork"]),
        fork_of=(o["base_tip"], o["head"]), initial_depth=1,
    )

    assert (outcome.unreadable_reason, outcome.unresolved_reason) == ("", "")
    assert outcome.fork is not None
    assert outcome.fork.sha == o["cut"]


async def test_the_origin_is_read_as_configured_and_not_rewritten_under_an_ambient_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``git remote get-url`` answers the URL git has ALREADY rewritten, so a correct origin read
    that way looks wrong and is written again on every run."""
    o = _target_and_fork(tmp_path)
    await ensure_material(_area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"]])
    config = _area(tmp_path).path("p", "r") / ".git" / "config"
    before = config.read_bytes(), config.stat().st_mtime_ns
    gitconfig = tmp_path / "ambient.gitconfig"
    gitconfig.write_text(f'[url "file:///nowhere/"]\n\tinsteadOf = file://{tmp_path}/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))

    outcome = await ensure_material(_area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["base_tip"]])

    assert outcome.unreadable_reason == ""
    assert (config.read_bytes(), config.stat().st_mtime_ns) == before
