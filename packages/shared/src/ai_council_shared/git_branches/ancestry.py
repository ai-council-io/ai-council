"""Whether one commit or branch is contained in another, by history."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ai_council_shared.git_branches.refs import BranchRef
from ai_council_shared.git_branches.runner import (
    _LOCAL_NAMESPACE,
    _REMOTE_HEAD_REF,
    _REMOTE_NAMESPACE,
    _is_ancestor,
    run_git,
)

#: :func:`commit_ancestry`'s three answers. Plain strings: they travel into log lines and journal
#: counters exactly as they are.
ANCESTOR = "ancestor"


NOT_ANCESTOR = "not_ancestor"


ANCESTRY_UNKNOWN = "unknown"


@dataclass(frozen=True)
class Ancestry:
    """Whether one commit is in another's history — or why git could not say.

    **What this does NOT do.** It never turns an unanswered question into a "no". That is the
    whole difference from :func:`_is_ancestor`, whose ``bool`` folds three exits into two:
    ``merge-base --is-ancestor`` exits 0 for yes, 1 for no, and 128 when either commit is not in
    the clone — and in a SHALLOW clone it exits 1 for an ancestor whose connecting history was
    never fetched. A reader that archives knowledge on a "no" (ADR-167) must not be handed one
    git never gave; that is the silence-as-fact shape of AF-379, one question over.

    ``reason`` is EMPTY exactly when ``verdict`` is git's own answer — the same load-bearing
    emptiness as ``BranchReport.unreadable_reason``.
    """

    verdict: str
    reason: str = ""


async def commit_ancestry(
    repo_dir: Path, ancestor: str, descendant: str, *, shallow: bool,
) -> Ancestry:
    """Is *ancestor* contained in *descendant*'s history? The same commit counts as contained.

    ``shallow`` is the caller's reading of :func:`is_shallow_clone` for this repository —
    passed in because a sweep asks this about one clone many times. In a shallow clone a
    NEGATIVE is not a verdict (see :class:`Ancestry`), so it comes back as
    :data:`ANCESTRY_UNKNOWN` with the reason; a positive still proves containment, because git
    walked a path that exists.
    """
    if not ancestor or not descendant:
        return Ancestry(ANCESTRY_UNKNOWN, "no commit to compare")
    if ancestor == descendant:
        return Ancestry(ANCESTOR)
    rc, _out, err = await run_git(
        repo_dir, "merge-base", "--is-ancestor", ancestor, descendant,
    )
    if rc == 0:
        return Ancestry(ANCESTOR)
    if rc == 1:
        if shallow:
            return Ancestry(
                ANCESTRY_UNKNOWN,
                "the clone is shallow, so git cannot prove the commit is not in the history",
            )
        return Ancestry(NOT_ANCESTOR)
    return Ancestry(
        ANCESTRY_UNKNOWN, err or f"git merge-base exited {rc} with nothing to say",
    )


async def merged_into(
    repo_dir: Path,
    *,
    target: BranchRef,
    candidates: list[str],
) -> list[str]:
    """Which of *candidates* are already merged into *target*.

    A branch is merged when its tip is reachable from the target — that is the
    whole definition, and git answers it directly with ``for-each-ref --merged``.
    One call per target rather than a merge-base probe per pair.

    This is the case ADR-061 §8 calls free: an ordinary merge makes the source's
    commits ancestors of the target, so knowledge flows by reachability. But the
    reachability question is answered by Cypher over the branch graph, not by
    asking git at read time — so the fact still has to be recorded as a
    ``MERGED_INTO`` edge, and something has to notice it. That something is this.

    Why git and not only the forge (B1.3): a human can merge locally and push the
    result without ever opening a merge request (ADR-061 §6 — Council is not
    necessarily in the loop). Such a merge is invisible to the forge API and
    plainly visible here.

    The target is excluded from its own result: a branch is not merged into
    itself.

    ``--merged`` takes a COMMIT, and the target is identified by its tip SHA for
    the same reason :func:`infer_parent` is: in a Council-side clone a branch
    name only resolves for the one branch that is checked out, so asking by name
    answered for one target out of 46 and returned an empty list — no error, no
    log line — for the rest.
    """
    if not target.name or not target.tip_sha or not candidates:
        return []
    rc, out, _ = await run_git(
        repo_dir, "for-each-ref", "--merged", target.tip_sha,
        "--format=%(refname)", "refs/heads", "refs/remotes/origin",
    )
    if rc != 0:
        return []

    reachable: set[str] = set()
    for line in out.splitlines():
        ref = line.strip()
        if not ref or ref == _REMOTE_HEAD_REF:
            continue
        if ref.startswith(_REMOTE_NAMESPACE):
            reachable.add(ref[len(_REMOTE_NAMESPACE):])
        elif ref.startswith(_LOCAL_NAMESPACE):
            reachable.add(ref[len(_LOCAL_NAMESPACE):])

    return [c for c in candidates if c != target.name and c in reachable]


async def first_parent_shas(repo_dir: Path, tip: str) -> set[str]:
    """Commits on *tip*'s FIRST-PARENT chain — the branch's own trunk.

    Reachability alone cannot tell a merge from descent: both make the source's
    tip an ancestor of the target's. The commit graph can, and this is where it
    is written down. A commit the target grew out of lies on its first-parent
    chain; a commit some merge brought in hangs off a merge commit's SECOND
    parent and never appears here.

    Without this the guard had to rest on a NAME — "the source is the default
    branch" — which covered one shape of descent and missed every other. A
    branch pushed before its first commit points at the default's tip, is
    therefore an ancestor of every branch in the repository, and was recorded as
    merged into all of them; the entry written on it became visible everywhere,
    including the default (D12, live 2026-08-02).

    One walk per target rather than a probe per pair, matching
    :func:`merged_into`.

    An unreadable or truncated history yields an empty set, which reads as "not
    descent" and keeps the caller's previous answer. That direction is chosen
    deliberately: a shallow clone must not start dropping real merges.
    """
    if not tip:
        return set()
    rc, out, _ = await run_git(repo_dir, "rev-list", "--first-parent", tip)
    if rc != 0:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip()}


async def contained_in(
    repo_dir: Path,
    *,
    target: BranchRef,
    candidates: list[BranchRef],
    on_progress: Callable[[str], None] | None = None,
) -> list[str]:
    """Candidates whose tip is an ancestor of *target*, asked by SHA alone.

    The same question :func:`merged_into` answers, asked in the one way that
    still works when the branch has no ref. ``for-each-ref --merged`` enumerates
    REFS, so it is structurally unable to speak about a branch that was deleted;
    ``merge-base --is-ancestor`` takes two commits and does not care whether
    anything points at them.

    That gap cost the commonest merge shape there is (D11, live 2026-08-02):
    "Merge pull request" plus "Delete branch" is one action, and by the next
    sweep the only pass that runs for the branch is the vanished rescue — which
    asked ``git cherry`` and nothing else. ``git cherry`` prints NOTHING when
    every commit is already in the target by ancestry, and an empty answer is
    read as "not merged", so §12 archived the knowledge of work that had just
    landed.

    Cheap for the caller it exists for: the vanished are few and each is asked
    about at most two targets. Not a replacement for :func:`merged_into`, which
    answers for every live branch in one call.

    Cannot invent a merge: an unknown or collected object makes git exit
    non-zero, which reads as "no".

    ``on_progress`` is told before every candidate. The reachability pass asks this about every
    live branch at once, and one git process per branch with nothing said in between is a
    silence that grows with the repository (ADR-168).
    """
    if not target.name or not target.tip_sha or not candidates:
        return []

    merged: list[str] = []
    for position, candidate in enumerate(candidates):
        if candidate.name == target.name or not candidate.tip_sha:
            continue
        if on_progress is not None:
            on_progress(f"{position + 1} of {len(candidates)} ({candidate.name})")
        if await _is_ancestor(repo_dir, candidate.tip_sha, target.tip_sha):
            merged.append(candidate.name)
    return merged


async def tips_containing(repo_dir: Path, commit: str) -> set[str] | None:
    """Tips of the branch refs whose history holds *commit* — one git process however many refs.

    The question :func:`contained_in` answers pair by pair, turned round: not "is this commit in
    that branch" for every branch, but "which branches hold this commit" once. The vanished-branch
    rescue asks it of every live branch, and pair by pair that was one process per branch per
    vanished branch — measured on the stand's mirror of ``big-crm`` (2026-09-25, 939 refs):
    13.3 ms a pair, 12.5 s a vanished branch, against 0.19 s for this one call (ADR-168).

    Compare the answer by TIP. A ref that moved after the caller listed its branches answers for
    its new tip, so the branch the caller holds is simply not found — which reads as "not
    contained", the direction that can miss a merge and never invent one.

    ``None`` when git could not answer — an unknown or collected object, an unreadable clone — so
    a caller can tell "no branch holds it" from "nobody could look". An empty *commit* is held by
    nothing.
    """
    if not commit:
        return set()
    rc, out, _ = await run_git(
        repo_dir, "for-each-ref", "--format=%(objectname)", "--contains", commit,
        _LOCAL_NAMESPACE, _REMOTE_NAMESPACE,
    )
    if rc != 0:
        return None
    return {line.strip() for line in out.splitlines() if line.strip()}
