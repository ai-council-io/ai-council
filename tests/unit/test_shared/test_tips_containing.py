"""``tips_containing`` answers what ``contained_in`` answers, once per commit instead of per pair.

The vanished-branch rescue asks "which live branch holds this commit" of every live branch, and
since ADR-168 it runs BEFORE the sweep's authoritative graph write — so its cost is now the write's
latency. Pair by pair it was one git process per live branch per vanished branch: measured on the
stand's mirror of ``big-crm`` (2026-09-25, 939 refs) at 12.5 s a vanished branch, against
0.19 s for one ``for-each-ref --contains``.

A faster answer is only worth having if it is the SAME answer, so the per-pair check is the oracle
here, asked about every (commit, branch) pair of a repository that holds each shape the rescue
meets: plain descent, a merge commit, a branch that moved on, and a tip whose ref is gone.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.ancestry import contained_in, tips_containing
from ai_council_shared.git_branches.refs import BranchRef

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, env={**os.environ, **_ENV},
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


def _repository(repo: Path) -> dict[str, str]:
    """Every shape the rescue meets. Returns the commits worth asking about, by label."""
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    asked = {"base": _commit(repo, "base.txt")}
    _git(repo, "checkout", "-q", "-b", "feat")
    asked["feat"] = _commit(repo, "feat.txt")
    _git(repo, "checkout", "-q", "-b", "stacked")
    asked["stacked"] = _commit(repo, "stacked.txt")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge feat", "feat")
    asked["merge"] = _git(repo, "rev-parse", "HEAD")
    # A branch whose ref is gone and whose commit is still in the object store: the rescue's
    # whole subject.
    _git(repo, "checkout", "-q", "-b", "gone", "main")
    asked["gone"] = _commit(repo, "gone.txt")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge gone", "gone")
    _git(repo, "branch", "-q", "-D", "gone")
    _git(repo, "checkout", "-q", "-b", "side", asked["base"])
    asked["side"] = _commit(repo, "side.txt")
    _git(repo, "checkout", "-q", "main")
    return asked


def _refs(repo: Path) -> list[BranchRef]:
    out = _git(repo, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
    return [BranchRef(name, sha) for name, sha in (line.split() for line in out.splitlines())]


@pytest.mark.asyncio
class TestItIsThePerPairAnswer:
    async def test_every_commit_against_every_branch(self, tmp_path: Path) -> None:
        repo = tmp_path / "shapes"
        asked = _repository(repo)
        refs = _refs(repo)

        agreed = {True: 0, False: 0}
        for label, commit in asked.items():
            holders = await tips_containing(repo, commit)
            assert holders is not None, f"control: git answered about {label}"
            for ref in refs:
                # Named apart from every branch: `contained_in` skips a candidate named like its
                # target, and the rescue only ever asks about a name no live branch carries.
                oracle = bool(await contained_in(
                    repo, target=ref, candidates=[BranchRef(f"asked/{label}", commit)],
                ))
                assert (ref.tip_sha in holders) is oracle, (
                    f"{label} in {ref.name}: per pair {oracle}, at once {not oracle}"
                )
                agreed[oracle] += 1

        assert agreed[True] and agreed[False], (
            f"control: the repository must hold both answers, got {agreed}"
        )


@pytest.mark.asyncio
class TestWhatItCannotSee:
    async def test_a_commit_git_does_not_have_is_nobody_could_look(self, tmp_path: Path) -> None:
        """The per-pair form answers "no" here, which is indistinguishable from a branch that
        does not hold the commit. This one says it could not look."""
        repo = tmp_path / "unknown"
        _repository(repo)
        missing = "dead" * 10

        assert await tips_containing(repo, missing) is None
        assert await contained_in(
            repo, target=_refs(repo)[0], candidates=[BranchRef("x", missing)],
        ) == [], "control: pair by pair it reads as a plain no"

    async def test_an_empty_commit_is_held_by_nothing(self, tmp_path: Path) -> None:
        repo = tmp_path / "empty"
        _repository(repo)

        assert await tips_containing(repo, "") == set()
