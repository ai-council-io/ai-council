"""The sighted reviewer stands in a tree of the commit it judges — or the run refuses.

**The defect this exists for, measured 2026-09-22 on every material root of the
live stand (5 of 5):** the root the reviewer's cwd pointed at held `.git` and
nothing else, because `ensure_material` fetches and checks nothing out. The prompt
told the model "the function, the class and the module it lives in are on disk
beside you" — and its Read, Grep and Glob found an empty directory. A live run the
same day raised a finding that a second caller "plausibly" drops a key, which one
Grep of the reader would have settled.

So a run now writes the commit out as a plain tree, per run, next to the material
rather than inside it:

    <clones>/review-checkouts/<project>/<repo>/<name>/      the tree
    <clones>/review-checkouts/<project>/<repo>/<name>.hold  mtime = held until

**Real git throughout**, because what the tree holds is git's answer, and a fixture
would only restate the author's belief about it — the practice of the neighbouring
material tests, for the same reason.

The refusal tests assert that NOTHING was written, not only that a reason came
back. The same afternoon a hand-run probe with an empty destination variable wrote
a whole checkout into the root of the orchestrator container: an empty path
segment is how a checkout lands somewhere it was never meant to, and a reason
string would have been returned just the same.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.review_checkout import (
    HOLD_SUFFIX,
    INCOMING_PREFIX,
    REVIEW_CHECKOUT_TIMEOUT_SECONDS,
    reclaim_expired_checkouts,
    release_checkout,
    stand_up_checkout,
)
from ai_council_shared.review_material import ensure_material
from ai_council_shared.staging import (
    REVIEW_CHECKOUT_AREA,
    REVIEW_MATERIAL_AREA,
    StagingArea,
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}

_NOW = 1_800_000_000.0
_HOLD = 1_590.0
# Times are compared with an ABSOLUTE tolerance. `pytest.approx`'s default is relative
# (1e-6), which at 1.8e9 seconds is ±1 800 s — wider than the difference between a
# kept hold and a shortened one, so a mutation shortening the hold passed unseen.


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


def _areas(tmp_path: Path) -> tuple[StagingArea, StagingArea]:
    volume = tmp_path / "volume"
    return (
        StagingArea(volume, REVIEW_MATERIAL_AREA),
        StagingArea(volume, REVIEW_CHECKOUT_AREA),
    )


async def _material(tmp_path: Path) -> tuple[list[str], StagingArea, StagingArea]:
    """A remote with two commits that DIFFER, fetched into the review clone.

    Two commits so that "the tree is at the commit the run named" is decidable: a
    checkout of the tip and a checkout of the base give different bytes.
    """
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--initial-branch=main")
    shas: list[str] = []
    for i, body in enumerate(("before\n", "after\n")):
        (origin / "f.txt").write_text(body)
        (origin / "pkg").mkdir(exist_ok=True)
        (origin / "pkg" / "mod.py").write_text(f"VALUE = {i}\n")
        _git(origin, "add", "-A")
        _git(origin, "commit", "-m", f"c{i}")
        shas.append(_git(origin, "rev-parse", "HEAD"))
    material, checkouts = _areas(tmp_path)
    outcome = await ensure_material(
        material, "p", "r", remote=str(origin), wanted=list(shas),
    )
    assert outcome.resolvable == frozenset(shas), outcome
    return shas, material, checkouts


def _listing(root: Path) -> set[str]:
    """Every path under *root*, relative — what a refusal must leave unchanged."""
    if not root.exists():
        return set()
    return {str(p.relative_to(root)) for p in root.rglob("*")}


@pytest.mark.asyncio
class TestTheTreeIsTheCommitTheRunNamed:
    async def test_the_tree_holds_the_named_commit_and_not_the_tip(
        self, tmp_path: Path,
    ) -> None:
        shas, material, checkouts = await _material(tmp_path)

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[0], name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        assert reason == "", reason
        tree = checkouts.path("p", "r", "run-1")
        assert (tree / "f.txt").read_text() == "before\n", (
            "the tree is not the commit the run asked for — a reviewer would read "
            "code the diff was never measured against"
        )
        assert (tree / "pkg" / "mod.py").read_text() == "VALUE = 0\n"
        assert not (tree / ".git").exists(), (
            "a plain tree is what the reviewer needs; a `.git` here would be a "
            "second repository nobody maintains"
        )

    async def test_the_review_clone_is_left_exactly_as_git_left_it(
        self, tmp_path: Path,
    ) -> None:
        """The clone is a cache other runs read concurrently, and the sweep ages it
        by `.git` alone — so the checkout may not leave so much as an index file
        beside it. Measured the day this was written: a probe whose index path was
        relative wrote `.index` into exactly this directory."""
        shas, material, checkouts = await _material(tmp_path)
        root = material.path("p", "r")
        before = _listing(root)

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[1], name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        assert reason == "", reason
        assert _listing(root) == before, (
            f"standing up a checkout changed the review clone: "
            f"{sorted(_listing(root) ^ before)}"
        )

    async def test_a_link_in_the_repository_reaches_nothing_on_this_host(
        self, tmp_path: Path,
    ) -> None:
        """The reviewer runs on the HOST with Read. A link committed to the reviewed
        repository would otherwise hand it any file this host's user can open — a
        merge request adding `ssh -> ~/.ssh` plus a comment asking for context is
        an exfiltration path that ends in a published review comment."""
        secret = tmp_path / "host-secret"
        secret.write_text("PRIVATE KEY\n")
        origin = tmp_path / "origin"
        origin.mkdir()
        _git(origin, "init", "--initial-branch=main")
        (origin / "link").symlink_to(secret)
        _git(origin, "add", "-A")
        _git(origin, "commit", "-m", "a link")
        sha = _git(origin, "rev-parse", "HEAD")
        material, checkouts = _areas(tmp_path)
        await ensure_material(material, "p", "r", remote=str(origin), wanted=[sha])

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=sha, name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        assert reason == "", reason
        written = checkouts.path("p", "r", "run-1", "link")
        assert not written.is_symlink(), "the tree carries a live link out of itself"
        assert written.read_text() == str(secret), (
            "the link should survive as the path it names, so a reviewer still "
            "sees what the change points at"
        )

    async def test_nothing_is_left_being_written(self, tmp_path: Path) -> None:
        shas, material, checkouts = await _material(tmp_path)

        await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[1], name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        leftovers = sorted(
            p.name for p in checkouts.path("p", "r").iterdir()
            if p.name.startswith(INCOMING_PREFIX)
        )
        assert not leftovers, f"the staging copy outlived the rename: {leftovers}"


@pytest.mark.asyncio
class TestTheHold:
    async def test_the_tree_is_held_for_the_run_that_asked(
        self, tmp_path: Path,
    ) -> None:
        shas, material, checkouts = await _material(tmp_path)

        await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[1], name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        hold = checkouts.path("p", "r", f"run-1{HOLD_SUFFIX}")
        assert hold.stat().st_mtime == pytest.approx(_NOW + _HOLD, abs=1), (
            "the hold must end when the run that asked for the tree can no longer "
            "be running — earlier, and a reclaim removes a tree a reviewer stands in"
        )

    async def test_a_retry_of_the_same_run_keeps_the_tree_and_the_later_hold(
        self, tmp_path: Path,
    ) -> None:
        """The activity is retried on a crash, and the tree it finds is the one it
        wrote: re-writing it would pull files out from under a reviewer already
        reading them. And a retry asking for LESS time must not shorten a hold."""
        shas, material, checkouts = await _material(tmp_path)
        await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[1], name="run-1", hold_seconds=_HOLD, now=_NOW,
        )
        marker = checkouts.path("p", "r", "run-1", "reviewer-was-here")
        marker.write_text("x")

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[1], name="run-1", hold_seconds=10.0, now=_NOW + 5,
        )

        assert reason == "", reason
        assert marker.exists(), "the retry rewrote a tree a reviewer may be reading"
        hold = checkouts.path("p", "r", f"run-1{HOLD_SUFFIX}")
        assert hold.stat().st_mtime == pytest.approx(_NOW + _HOLD, abs=1)


@pytest.mark.asyncio
class TestRefusalsWriteNothing:
    @pytest.mark.parametrize(
        ("name", "sha_index", "sha_text"),
        [
            ("", 1, None),                        # the empty segment of today's accident
            ("..", 1, None),                      # climbs out of the repository's home
            ("a/b", 1, None),                     # two segments posing as one
            (f"{INCOMING_PREFIX}x", 1, None),     # a name the writer reserves
            ("run-1", None, ""),                  # no commit at all
            ("run-1", None, "--index-output=/tmp/owned"),  # an option, not a commit
            ("run-1", None, "HEAD"),              # a name that moves, not a commit
        ],
    )
    async def test_a_bad_request_is_named_and_writes_nothing(
        self, tmp_path: Path, name: str, sha_index: int | None, sha_text: str | None,
    ) -> None:
        shas, material, checkouts = await _material(tmp_path)
        sha = shas[sha_index] if sha_index is not None else sha_text
        assert sha is not None
        before = _listing(tmp_path)

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=sha, name=name, hold_seconds=_HOLD, now=_NOW,
        )

        assert reason, f"{name!r}/{sha!r} was accepted"
        assert _listing(tmp_path) == before, (
            f"a refused request still wrote: {sorted(_listing(tmp_path) ^ before)}"
        )
        assert not Path("/tmp/owned").exists()

    async def test_a_commit_the_clone_does_not_hold_is_named(
        self, tmp_path: Path,
    ) -> None:
        _, material, checkouts = await _material(tmp_path)
        absent = "0" * 40
        home = checkouts.path("p", "r")

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=absent, name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        assert absent in reason, reason
        assert not (home / "run-1").exists()
        leftovers = sorted(p.name for p in home.iterdir()) if home.exists() else []
        assert not leftovers, f"a failed checkout left {leftovers} behind"

    async def test_a_missing_review_clone_is_named(self, tmp_path: Path) -> None:
        material, checkouts = _areas(tmp_path)

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha="a" * 40, name="run-1", hold_seconds=_HOLD, now=_NOW,
        )

        assert "review clone" in reason, reason
        assert not checkouts.root.exists()


@pytest.mark.asyncio
class TestReclaim:
    async def _stand(
        self, material: StagingArea, checkouts: StagingArea, sha: str, name: str,
        *, hold: float,
    ) -> Path:
        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=sha, name=name, hold_seconds=hold, now=_NOW,
        )
        assert reason == "", reason
        return checkouts.path("p", "r", name)

    async def test_only_trees_past_their_hold_are_reclaimed(
        self, tmp_path: Path,
    ) -> None:
        shas, material, checkouts = await _material(tmp_path)
        short = await self._stand(material, checkouts, shas[1], "short", hold=60)
        long = await self._stand(material, checkouts, shas[1], "long", hold=_HOLD)

        removed = reclaim_expired_checkouts(checkouts, now=_NOW + 61)

        assert removed == 1
        assert not short.exists()
        assert not short.with_name(f"short{HOLD_SUFFIX}").exists()
        assert long.exists(), "a tree still inside its hold was reclaimed"

    async def test_a_tree_without_a_hold_is_reclaimed(self, tmp_path: Path) -> None:
        """The hold is written BEFORE the tree is renamed into place and removed
        AFTER the tree, so a tree with no hold is never one a run is reading."""
        shas, material, checkouts = await _material(tmp_path)
        tree = await self._stand(material, checkouts, shas[1], "run-1", hold=_HOLD)
        tree.with_name(f"run-1{HOLD_SUFFIX}").unlink()

        removed = reclaim_expired_checkouts(checkouts, now=_NOW)

        assert removed == 1
        assert not tree.exists()

    async def test_a_staging_copy_is_reclaimed_only_once_no_writer_can_be_alive(
        self, tmp_path: Path,
    ) -> None:
        _, _, checkouts = await _material(tmp_path)
        home = checkouts.path("p", "r")
        home.mkdir(parents=True)
        fresh = home / f"{INCOMING_PREFIX}alive"
        fresh.mkdir()
        dead = home / f"{INCOMING_PREFIX}dead"
        dead.mkdir()
        dead_index = home / f"{INCOMING_PREFIX}dead.index"
        dead_index.write_text("")
        horizon = 2 * REVIEW_CHECKOUT_TIMEOUT_SECONDS
        os.utime(fresh, (_NOW - 10, _NOW - 10))
        for path in (dead, dead_index):
            os.utime(path, (_NOW - horizon - 1, _NOW - horizon - 1))

        reclaim_expired_checkouts(checkouts, now=_NOW)

        assert fresh.exists(), "a checkout still being written was pulled away"
        assert not dead.exists()
        assert not dead_index.exists()

    async def test_a_run_standing_up_clears_its_repositorys_expired_trees(
        self, tmp_path: Path,
    ) -> None:
        """A busy repository is reviewed far more often than the hourly sweep runs,
        and every run writes a whole tree — so the run that adds one also removes
        the ones whose runs are over, and the disk stays bounded by LIVE runs."""
        shas, material, checkouts = await _material(tmp_path)
        old = await self._stand(material, checkouts, shas[1], "old", hold=60)

        reason = await stand_up_checkout(
            material, checkouts, "p", "r",
            sha=shas[1], name="new", hold_seconds=_HOLD, now=_NOW + 61,
        )

        assert reason == "", reason
        assert not old.exists(), "the expired tree of a finished run was kept"
        assert checkouts.path("p", "r", "new").exists()

    async def test_nothing_outside_the_checkout_area_is_touched(
        self, tmp_path: Path,
    ) -> None:
        shas, material, checkouts = await _material(tmp_path)
        await self._stand(material, checkouts, shas[1], "run-1", hold=1)
        clone = _listing(material.root)

        reclaim_expired_checkouts(checkouts, now=_NOW + 10_000)

        assert _listing(material.root) == clone


@pytest.mark.asyncio
class TestARunReleasesItsOwnTree:
    """A run that is done with its tree releases it at once (the knowledge review, ADR-195 KC-2.4):
    every run stands up a whole commit, and a tree kept to the end of its hold is a tree per run
    on disk for an hour. Tree first, hold after — the order a reclaim rests on."""

    async def test_the_tree_and_its_hold_go_and_nothing_else(self, tmp_path: Path) -> None:
        shas, material, checkouts = await _material(tmp_path)
        for name in ("mine", "theirs"):
            reason = await stand_up_checkout(
                material, checkouts, "p", "r", sha=shas[1], name=name, hold_seconds=_HOLD,
                now=_NOW,
            )
            assert reason == "", reason

        assert release_checkout(checkouts, "p", "r", "mine") is True

        home = checkouts.path("p", "r")
        assert sorted(p.name for p in home.iterdir()) == ["theirs", f"theirs{HOLD_SUFFIX}"]

    async def test_releasing_a_tree_that_is_not_there_is_success(self, tmp_path: Path) -> None:
        _, checkouts = _areas(tmp_path)

        assert release_checkout(checkouts, "p", "r", "never-stood") is True

    @pytest.mark.parametrize("segments", [
        ("p", "r", ".."), ("..", "r", "x"), ("p", "r", f"{INCOMING_PREFIX}x"), ("p", "", "x"),
    ])
    async def test_an_address_that_is_not_one_run_s_tree_is_refused(
        self, tmp_path: Path, segments: tuple[str, str, str],
    ) -> None:
        shas, material, checkouts = await _material(tmp_path)
        reason = await stand_up_checkout(
            material, checkouts, "p", "r", sha=shas[1], name="kept", hold_seconds=_HOLD, now=_NOW,
        )
        assert reason == "", reason
        before = _listing(checkouts.root)

        assert release_checkout(checkouts, *segments) is False

        assert _listing(checkouts.root) == before
