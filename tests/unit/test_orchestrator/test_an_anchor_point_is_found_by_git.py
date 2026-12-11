"""Which observation of a line first holds a clean tree's HEAD, asked of git (ADR-233 BR-D1; BR-3.1c).

graph-service places a HEAD that an observation names; every other HEAD — committed locally and pushed under a
later tip, a tree standing behind its line — is placed by the branch sweep, which holds the clone. Real git,
real clones: a full one, where a negative is a verdict, and a ``--depth`` one like Council's own, where a
negative is proven only the other way round (the tip is an ancestor of the HEAD, so older than it).

The discriminating inputs: a HEAD pushed under a LATER tip (an exact-match rule cannot place it, the tip
current at the sweep is not its point); a journal cut by a move git did not prove forward (a bisection over
the whole journal answers wrong); a shallow clone (without the reverse proof every negative is undecided).
"""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest
from ai_council_proto.ai_council.graph.v1 import LineObservation, UnplacedLine, UnplacedWork
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_UNKNOWN
from ai_council_shared.git_branches.ancestry import ANCESTOR, ANCESTRY_UNKNOWN, NOT_ANCESTOR
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import RepoToSync
from orchestrator_service.anchor_placement import Found, first_holding, holds

from tests.unit.test_orchestrator.branch_sweep_repo import PID, REPO, SweepGraph, build, git, sweeping

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.asyncio

_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}
_NOT_PUSHED = "1" * 40


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_text(name, encoding="utf-8")
    _git(work, "add", name)
    _git(work, "commit", "-m", name)
    return _git(work, "rev-parse", "HEAD")


def _history(root: Path, count: int = 6) -> tuple[Path, list[str], str]:
    """An origin whose ``main`` is ``c0..c{count-1}``, and a ``side`` branch cut at ``c1`` with one commit."""
    origin, work = root / "origin.git", root / "work"
    _git(root, "init", "--bare", "-b", "main", str(origin))
    _git(root, "clone", str(origin), str(work))
    commits = [_commit(work, f"c{i}") for i in range(count)]
    _git(work, "checkout", "-b", "side", commits[1])
    side = _commit(work, "s1")
    _git(work, "push", "origin", "main", "side")
    return origin, commits, side


def _clone(root: Path, origin: Path, *depth: str) -> Path:
    clone = root / f"clone{'-'.join(depth) or '-full'}"
    _git(root, "clone", *depth, "--no-single-branch", f"file://{origin}", str(clone))
    return clone


def _journal(*tips: tuple[str, str]) -> list[LineObservation]:
    return [LineObservation(seq=i + 1, sha=sha, move=move) for i, (sha, move) in enumerate(tips)]


async def _first(clone: Path, work: str, journal: list[LineObservation], *, shallow: bool = False) -> tuple[Found, int]:
    """The answer, and how many tips git was asked about."""
    asked: list[str] = []

    async def ask(tip: str) -> str:
        asked.append(tip)
        return await holds(clone, work, tip, shallow=shallow)

    return await first_holding(journal, ask), len(asked)


class TestTheFirstObservationThatHoldsTheWork:
    async def test_a_head_pushed_under_a_later_tip_takes_that_tip_s_observation(self, tmp_path: Path) -> None:
        """Committed locally at c2, pushed with c3 on top: no observation names c2. Its point is the
        observation that first held it — not the one before, and not the tip current at the sweep."""
        origin, c, _side = _history(tmp_path)
        clone = _clone(tmp_path, origin)

        found, _ = await _first(clone, c[2], _journal(
            (c[1], ""), (c[3], TIP_MOVE_FORWARD), (c[5], TIP_MOVE_FORWARD),
        ))

        assert found == Found(seq=2, sha=c[3])

    async def test_a_tree_behind_its_line_takes_the_first_observation(self, tmp_path: Path) -> None:
        """A tree at c1 while the journal starts at c3: the work was on the line before the server watched."""
        origin, c, _side = _history(tmp_path)
        clone = _clone(tmp_path, origin)

        found, _ = await _first(clone, c[1], _journal((c[3], ""), (c[5], TIP_MOVE_FORWARD)))

        assert found == Found(seq=1, sha=c[3])

    async def test_a_head_no_tip_holds_yet_is_decided_and_not_placed(self, tmp_path: Path) -> None:
        origin, c, _side = _history(tmp_path)
        clone = _clone(tmp_path, origin)

        found, _ = await _first(clone, c[4], _journal((c[1], ""), (c[3], TIP_MOVE_FORWARD)))

        assert found == Found(), "no tip holds c4 yet: nothing to place, and nothing undecided"

    async def test_a_head_the_clone_never_had_is_undecided(self, tmp_path: Path) -> None:
        """Not pushed yet: git cannot place an object it does not have, and a guess would be a wrong point."""
        origin, c, _side = _history(tmp_path)
        clone = _clone(tmp_path, origin)

        found, _ = await _first(clone, _NOT_PUSHED, _journal((c[1], ""), (c[3], TIP_MOVE_FORWARD)))

        assert found.decided is False
        assert found.seq == 0

    async def test_a_move_git_did_not_prove_forward_cuts_the_bisection(self, tmp_path: Path) -> None:
        """c4 holds c3; then the line went to ``side`` (unknown) and back to c5. Bisecting the journal as
        one history asks ``side`` (no) and answers 3 — the first observation that holds c3 is 1."""
        origin, c, side = _history(tmp_path)
        clone = _clone(tmp_path, origin)

        found, _ = await _first(clone, c[3], _journal(
            (c[4], ""), (side, TIP_MOVE_UNKNOWN), (c[5], TIP_MOVE_UNKNOWN),
        ))

        assert found == Found(seq=1, sha=c[4])

    async def test_a_long_forward_run_is_bisected(self, tmp_path: Path) -> None:
        origin, c, _side = _history(tmp_path, count=17)
        clone = _clone(tmp_path, origin)
        journal = _journal((c[0], ""), *((sha, TIP_MOVE_FORWARD) for sha in c[1:]))

        found, asked = await _first(clone, c[11], journal)

        assert found == Found(seq=12, sha=c[11])
        assert asked <= 6, f"{asked} questions for a journal of {len(journal)}: the run was walked, not bisected"


class TestAShallowCloneProvesANegativeTheOtherWayRound:
    async def test_a_tip_older_than_the_head_does_not_hold_it(self, tmp_path: Path) -> None:
        """``--depth`` like Council's clone (``main`` truncated at c3): ``merge-base`` cannot say c5 is NOT in
        c4, but it can say c4 is in c5's history, and a commit newer than a tip is not in it."""
        origin, c, _side = _history(tmp_path, count=8)
        clone = _clone(tmp_path, origin, "--depth=5")
        assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"

        assert await holds(clone, c[5], c[4], shallow=True) == NOT_ANCESTOR
        assert await holds(clone, c[5], c[6], shallow=True) == ANCESTOR
        found, _ = await _first(clone, c[5], _journal(
            (c[4], ""), (c[6], TIP_MOVE_FORWARD), (c[7], TIP_MOVE_FORWARD),
        ), shallow=True)
        assert found == Found(seq=2, sha=c[6])

    async def test_an_unrelated_tip_stays_undecided(self, tmp_path: Path) -> None:
        """``side`` neither holds c5 nor is in its history: a shallow clone cannot prove the negative, and
        undecided is the only honest answer."""
        origin, c, side = _history(tmp_path, count=8)
        clone = _clone(tmp_path, origin, "--depth=5")
        assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"

        assert await holds(clone, c[5], side, shallow=True) == ANCESTRY_UNKNOWN


def _unplaced(clone: Path) -> tuple[list[UnplacedLine], list[str]]:
    """``line`` is ``line0..line3`` over ``base``; the journal saw line0, line2, line3; a clean tree stood
    at line1, which no observation names."""
    shas = [git(clone, "rev-parse", f"line~{n}") for n in (3, 2, 1, 0)]
    journal = _journal((shas[0], ""), (shas[2], TIP_MOVE_FORWARD), (shas[3], TIP_MOVE_FORWARD))
    return [UnplacedLine(
        branch="line", works=[UnplacedWork(over=shas[1], entry_fqns=[f"{PID}::knowledge/note/k"])],
        observations=journal,
    )], shas


class TestTheSweepPlacesAfterItsWrite:
    async def test_the_sweep_sends_the_observation_git_proved(self, tmp_path: Path) -> None:
        clones = tmp_path / "clones"
        build(clones / PID / "r", branches=1)
        graph = SweepGraph()
        graph.unplaced, shas = _unplaced(clones / PID / "r")

        with sweeping(graph, clones):
            result = await mod.sync_project_branches(PID, [RepoToSync(name="r", repo_id=REPO, default_branch="main")])

        sent = [(p.branch, p.over, p.seq, p.sha) for request in graph.placements for p in request.placements]
        assert sent == [("line", shas[1], 2, shas[2])]
        assert not [error for error in result.errors if "anchor points" in error], result.errors

    async def test_a_refused_write_asks_nothing(self, tmp_path: Path) -> None:
        """The journal is numbered by the write: without it there is nothing to place against."""
        clones = tmp_path / "clones"
        build(clones / PID / "r", branches=1)
        graph = SweepGraph()
        graph.unplaced, _ = _unplaced(clones / PID / "r")
        graph.refuse = True

        with sweeping(graph, clones):
            await mod.sync_project_branches(PID, [RepoToSync(name="r", repo_id=REPO, default_branch="main")])

        assert graph.placements == []
