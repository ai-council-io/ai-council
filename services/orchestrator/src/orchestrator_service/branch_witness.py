"""Own work a branch was seen carrying — what tells a fast-forward merge from descent.

ADR-061 amendment 2026-10-28. Reachability cannot tell "the source was merged into the default" from
"the default grew out of the source" when the merge was a fast-forward: no merge commit is made, the
source's tip lands on the default's FIRST-PARENT chain, and that is exactly where a branch pushed
before its first commit sits too. Rule D12 reads every such tip as descent, because publishing an
empty branch's knowledge to the default is the worst direction there is
(`knowledge/decision/4569e85b2e9f4b508be001b27ffae7b9`). So a branch merged by `git merge --ff-only`
and a push — no merge request, no merge commit — never got ``MERGED_INTO``, and its knowledge stayed
hidden from the line that now holds its work (240 entries on 2026-10-28,
`knowledge/note/c9ac2fd33c67429b9fd01bd0670b787d`).

What separates the two shapes is history, not topology: a branch that carried work of its own was,
at some moment, AHEAD of the default — its tip held a commit the default did not. That is a positive
fact git gives at the time and cannot give later: the clone is shallow (`fetch --depth=50`), and once
the default has moved on, even "is this the direct parent" may answer no. So the fact is recorded
when it is seen (``own_work_seen``, stored on ``:Branch.own_work_sha``) and judged when the merge
happens (``fast_forward_into_default``).

Both halves rest on POSITIVE answers only. The observation asks which tips hold the default's tip
(``for-each-ref --contains``): a tip that holds it and is not it is strictly ahead, whatever the
clone's depth, and a truncated history can only hide a branch from it. The judgement asks whether a
recorded witness sits on the default's first-parent chain: a truncated chain can only miss it. A
merge is never invented; where none can be proven the sweep says so (``merge_unproven``).

What it does not tell apart: a branch cut from a default commit nobody had pushed yet reads as ahead
until the default is pushed, and then as fast-forwarded into it. Git says the same — the commits are
in the default — and the knowledge written on it describes code the default now holds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ai_council_shared.branch_vocabulary import MERGE_PROOF_SETTLED, MERGE_PROOF_UNPROVEN
from ai_council_shared.git_branches.refs import BranchRef

__all__ = ["BranchHistory", "fast_forward_into_default", "merge_proof", "own_work_seen"]


@dataclass(frozen=True)
class BranchHistory:
    """What the merge passes know about each branch's past, by branch name.

    ``trunks`` — every live branch's first-parent chain, read this pass (D12). ``own_work`` — the
    commits each branch was seen carrying ahead of the default, read from the graph: the sweep's own
    observations and the HEADs knowledge was written on while the writer's tree was ahead.
    """

    trunks: Mapping[str, set[str]] = field(default_factory=dict)
    own_work: Mapping[str, frozenset[str]] = field(default_factory=dict)


def own_work_seen(
    refs: Sequence[BranchRef], default_branch: str, holders: set[str] | None,
) -> dict[str, str]:
    """The branches strictly ahead of the default right now, each with the tip that proves it.

    ``holders`` are the tips whose history holds the default's tip (``tips_containing``); ``None``
    when git could not answer, and then nothing is seen. A tip equal to the default's is not ahead —
    it is the empty branch D12 exists for.
    """
    default = next((ref for ref in refs if ref.name == default_branch), None)
    if default is None or not default.tip_sha or not holders:
        return {}
    return {
        ref.name: ref.tip_sha
        for ref in refs
        if ref.name != default_branch and ref.tip_sha and ref.tip_sha != default.tip_sha
        and ref.tip_sha in holders
    }


def fast_forward_into_default(
    source: str,
    target: str,
    default_branch: str,
    trunk: set[str],
    own_work: Mapping[str, frozenset[str]],
) -> bool:
    """Was *source*, whose tip sits on *target*'s first-parent chain, fast-forwarded into it?

    Yes only when *target* is the default and a commit *source* was seen carrying ahead of the
    default is on that chain now. Into any other branch the old answer stands — descent — because
    the witness says "ahead of the default", not "ahead of that branch".
    """
    if not default_branch or target != default_branch or source == default_branch:
        return False
    return not own_work.get(source, frozenset()).isdisjoint(trunk)


def merge_proof(
    refs: Sequence[BranchRef], default_branch: str, history: BranchHistory,
) -> dict[str, str] | None:
    """Per branch: is its standing toward the default provable? ``None`` when this pass did not read the
    default's first-parent chain — nothing is judged, and the verdict on record stands.

    ``unproven`` — the tip is on the default's chain (the default holds it) and no witness of the
    branch's own work is there: either it was fast-forwarded in before anything saw it ahead, or it has
    no work of its own yet. Git cannot say which, so the knowledge stays where it was written, and
    the readers who miss it are told why. ``settled`` — anything else: ahead, merged by its own work's
    evidence, or not in the default at all.
    """
    trunk = history.trunks.get(default_branch)
    if not default_branch or not trunk:
        return None
    return {
        ref.name: (
            MERGE_PROOF_UNPROVEN
            if ref.tip_sha in trunk and history.own_work.get(ref.name, frozenset()).isdisjoint(trunk)
            else MERGE_PROOF_SETTLED
        )
        for ref in refs
        if ref.name != default_branch
    }
