"""How a branch's tip moved since the graph's last tip of it, judged by git (ADR-233 BR-D2).

The branch sweep stamps it on each ``BranchSpec`` it reports; the graph numbers every tip it is told (the
line's journal of observations, ``graph_service.domain.line_journal``), and a move git proved is not
forward opens a new epoch of that journal.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_REWRITTEN, TIP_MOVE_UNKNOWN
from ai_council_shared.git_branches.ancestry import ANCESTOR, ANCESTRY_UNKNOWN, commit_ancestry

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_proto.ai_council.graph.v1 import BranchSpec

__all__ = ["judge_tip_moves"]


async def judge_tip_moves(
    specs: Sequence[BranchSpec],
    previous: Mapping[str, str],
    repo_dir: Path,
    *,
    shallow: bool,
    beat: Callable[[str], None] = lambda _what: None,
) -> None:
    """Stamp each branch whose tip moved with how it moved (``BranchSpec.tip_move``, ADR-233 BR-D2).

    The graph numbers every tip it is told (the line's journal of observations); a move git PROVED is
    not forward — the new tip does not contain the old, a force-push — opens a new epoch of it. One
    ``merge-base --is-ancestor`` per branch that moved; none for a branch that did not, or that the graph
    had no tip for (``previous`` is what it last recorded).

    **What this does NOT do.** It never calls a move rewritten on a guess: in a shallow clone, or when
    the old tip is an object this clone no longer has, git cannot prove a negative, and the move is
    ``unknown`` — the epoch stays and the observation says so. A merged branch and a merge request's
    line are not in ``previous`` and are not judged. ``beat`` tells the activity the pass is alive
    before each git question.
    """
    for spec in specs:
        before = previous.get(spec.name, "")
        if not before or not spec.tip_sha or before == spec.tip_sha:
            continue
        beat(f"tip moves: did {spec.name} move forward")
        verdict = await commit_ancestry(repo_dir, before, spec.tip_sha, shallow=shallow)
        spec.tip_move = (
            TIP_MOVE_FORWARD if verdict.verdict == ANCESTOR
            else TIP_MOVE_UNKNOWN if verdict.verdict == ANCESTRY_UNKNOWN
            else TIP_MOVE_REWRITTEN
        )
