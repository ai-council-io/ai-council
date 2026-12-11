"""How a branch's tip moved since the graph's last tip of it, judged by git (ADR-233 BR-D2; BR-3.1).

The line's journal of observations opens a new epoch only on a move git PROVED is not forward — a
force-push, whose new tip does not contain the old. Real git, real clones: a full one, where a negative is
a verdict, and a ``--depth`` one like Council's own, where it is not and the move is ``unknown``.
"""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import BranchSpec
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_REWRITTEN, TIP_MOVE_UNKNOWN
from ai_council_shared.git_branches.runner import is_shallow_clone
from orchestrator_service.tip_moves import judge_tip_moves

if TYPE_CHECKING:
    from pathlib import Path

_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_text(name, encoding="utf-8")
    _git(work, "add", name)
    _git(work, "commit", "-m", name)
    return _git(work, "rev-parse", "HEAD")


def _world(root: Path) -> tuple[Path, Path, dict[str, str]]:
    """An origin with ``main`` and ``feat``; a developer's checkout; the tips before the move."""
    origin, work = root / "origin.git", root / "work"
    _git(root, "init", "--bare", "-b", "main", str(origin))
    _git(root, "clone", str(origin), str(work))
    _commit(work, "base")
    _git(work, "push", "origin", "main")
    _git(work, "checkout", "-b", "feat")
    old = _commit(work, "f1")
    _git(work, "push", "origin", "feat")
    return origin, work, {"feat": old, "main": _git(work, "rev-parse", "main")}


def _clone(root: Path, origin: Path, *depth: str) -> Path:
    clone = root / f"clone{len(depth)}"
    _git(root, "clone", *depth, "--no-single-branch", f"file://{origin}", str(clone))
    return clone


async def _judged(clone: Path, previous: dict[str, str], tips: dict[str, str]) -> dict[str, str]:
    specs = [BranchSpec(name=name, tip_sha=tip) for name, tip in tips.items()]
    await judge_tip_moves(specs, previous, clone, shallow=await is_shallow_clone(clone))
    return {spec.name: spec.tip_move for spec in specs}


class TestAFullClone:
    async def test_a_new_commit_on_top_is_forward(self, tmp_path: Path) -> None:
        origin, work, before = _world(tmp_path)
        new = _commit(work, "f2")
        _git(work, "push", "origin", "feat")
        clone = _clone(tmp_path, origin)

        moves = await _judged(clone, before, {"feat": new, "main": before["main"]})

        assert moves == {"feat": TIP_MOVE_FORWARD, "main": ""}

    async def test_a_force_push_is_rewritten(self, tmp_path: Path) -> None:
        origin, work, before = _world(tmp_path)
        _git(work, "reset", "--hard", "main")
        new = _commit(work, "g1")
        _git(work, "push", "--force", "origin", "feat")
        # The clone holds the old tip too, as Council's does until gc: git can then say "not contained".
        clone = _clone(tmp_path, origin)
        _git(clone, "fetch", str(work), f"{before['feat']}:refs/kept/old")

        moves = await _judged(clone, before, {"feat": new})

        assert moves == {"feat": TIP_MOVE_REWRITTEN}

    async def test_a_line_the_graph_never_had_is_not_judged(self, tmp_path: Path) -> None:
        origin, _work, before = _world(tmp_path)
        clone = _clone(tmp_path, origin)

        moves = await _judged(clone, {}, {"feat": before["feat"]})

        assert moves == {"feat": ""}


class TestAShallowClone:
    async def test_a_force_push_is_unknown_not_rewritten(self, tmp_path: Path) -> None:
        """A shallow clone cannot prove a negative; an epoch opened on a guess would cut a line's journal
        where nothing was rewritten."""
        origin, work, before = _world(tmp_path)
        _git(work, "reset", "--hard", "main")
        new = _commit(work, "g1")
        _git(work, "push", "--force", "origin", "feat")
        clone = _clone(tmp_path, origin, "--depth=1")

        moves = await _judged(clone, before, {"feat": new})

        assert moves == {"feat": TIP_MOVE_UNKNOWN}

    async def test_a_forward_move_inside_the_depth_is_still_forward(self, tmp_path: Path) -> None:
        origin, work, before = _world(tmp_path)
        new = _commit(work, "f2")
        _git(work, "push", "origin", "feat")
        clone = _clone(tmp_path, origin, "--depth=50")

        moves = await _judged(clone, before, {"feat": new})

        assert moves == {"feat": TIP_MOVE_FORWARD}
