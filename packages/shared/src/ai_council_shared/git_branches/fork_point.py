"""Where a branch under review left its base — the start of its own change."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ai_council_shared.git_branches.runner import run_git


@dataclass(frozen=True)
class ForkPoint:
    """Where a branch's own change begins, or why that cannot be named.

    Exactly one of three shapes: ``sha`` set (the change is ``sha..head``); ``reason`` set and
    ``needs_history`` False (no fork point exists — a person reads why); ``reason`` set and
    ``needs_history`` True (the clone is too shallow to answer, and deepening it will).
    """

    sha: str = ""
    #: The commit of the base line that took the branch in, when it is already merged there by
    #: a merge commit. Empty for a branch that is not merged (or was squashed).
    merged_at: str = ""
    reason: str = ""
    needs_history: bool = False


async def review_fork_point(repo_dir: Path, *, base_tip: str, head: str) -> ForkPoint:
    """The commit a review of *head* compares against: where the branch left *base_tip*'s line.

    **What this does NOT do.** It measures against the line the caller names and no other: a
    task cut from a release branch, asked about against the default branch, gets the point
    where it left the DEFAULT line, so the release's own commits arrive as part of the task.
    The branch road names the default branch because that is what the overlay is built
    against; naming the merge request's target instead is a separate decision (ADR-169).
    It cannot recover where a FAST-FORWARDED branch began — git keeps no record of it — and
    says so rather than reviewing nothing as if nothing had changed.

    Three histories, three rules:

    * **not merged** (or merged by a squash, which leaves the branch's commits outside the
      base): ``merge-base(base_tip, head)``. Comparing with the tip instead — what the branch
      road did until 2026-09-26 — compares two trees, so everything the base gained after
      the cut arrives as the branch's change with its sign reversed (270 files for a 24-file
      merge request, measured in production);
    * **merged by a merge commit**: the base then holds the whole branch, so the ordinary
      merge-base IS the branch tip and the change reads empty. The change the merge request
      carried is measured from ``merge-base(M^1, head)``, where M is the first commit of the
      base's first-parent line that contains the head — the merge that took it in;
    * **fast-forwarded**: the head sits on the base's own first-parent line, and git kept no
      trace of where the branch began. Refused by name.

    A shallow clone that cannot see far enough answers ``needs_history`` instead of a
    plausible wrong commit: an empty merge-base, or one that is a shallow boundary (whose
    parents are hidden), is a question about depth, not an answer.
    """
    if not base_tip or not head:
        return ForkPoint(reason="the range names no base line or no head")
    if base_tip == head:
        return ForkPoint(reason=(
            f"the branch points at the same commit as its base ({head[:12]}), so it has no "
            f"change of its own to review"
        ))
    shallow = await _shallow_boundaries(repo_dir)

    rc, _, stderr = await run_git(repo_dir, "merge-base", "--is-ancestor", head, base_tip)
    if rc not in (0, 1):
        return ForkPoint(reason=(
            f"git could not say whether {head[:12]} is already part of {base_tip[:12]}: "
            f"{stderr or 'git said nothing'}"
        ))
    if rc == 1:
        return await _fork_of_an_unmerged_head(
            repo_dir, base_tip=base_tip, head=head, shallow=shallow,
        )

    # Merged: find the base-line commit that took the head in.
    rc, stdout, stderr = await run_git(
        repo_dir, "rev-list", "--first-parent", "--ancestry-path", "--reverse",
        f"{head}..{base_tip}",
    )
    if rc != 0:
        return ForkPoint(reason=(
            f"git could not walk {base_tip[:12]} back to {head[:12]}: "
            f"{stderr or 'git said nothing'}"
        ))
    line = stdout.split()
    if not line:
        # The head is reachable from the tip yet no first-parent commit descends from it:
        # the head IS on the base line, and the base simply moved past it.
        return ForkPoint(reason=_FAST_FORWARD_REASON.format(head=head[:12]))
    taken_in = line[0]
    rc, stdout, _ = await run_git(repo_dir, "rev-parse", f"{taken_in}^1")
    first_parent = stdout.strip() if rc == 0 else ""
    if not first_parent:
        return ForkPoint(needs_history=True, reason=(
            f"the review clone does not reach the parent of {taken_in[:12]}, the commit "
            f"that took {head[:12]} in"
        ))
    rc, _, _ = await run_git(repo_dir, "merge-base", "--is-ancestor", head, first_parent)
    if rc == 0 or first_parent == head:
        # The head was already on the line before M: nothing but a fast-forward puts it
        # there without a merge commit of its own.
        return ForkPoint(reason=_FAST_FORWARD_REASON.format(head=head[:12]))
    fork = await _fork_of_an_unmerged_head(
        repo_dir, base_tip=first_parent, head=head, shallow=shallow,
    )
    if fork.sha:
        return ForkPoint(sha=fork.sha, merged_at=taken_in)
    return fork


#: A fast-forwarded branch left no merge commit, and git records nothing else about where it
#: began. The sentence names the head so the reader can find it in the log.
_FAST_FORWARD_REASON = (
    "{head} was fast-forwarded into its base, and git keeps no record of where such a branch "
    "began, so there is no change of its own left to review"
)


async def _fork_of_an_unmerged_head(
    repo_dir: Path, *, base_tip: str, head: str, shallow: frozenset[str],
) -> ForkPoint:
    """``merge-base(base_tip, head)``, refusing an answer the clone's depth cannot vouch for."""
    rc, stdout, stderr = await run_git(repo_dir, "merge-base", base_tip, head)
    sha = stdout.strip() if rc == 0 else ""
    if not sha:
        if shallow:
            return ForkPoint(needs_history=True, reason=(
                f"the review clone is too shallow to find where {head[:12]} left "
                f"{base_tip[:12]}"
            ))
        return ForkPoint(reason=(
            f"{base_tip[:12]} and {head[:12]} share no history, so there is no point the "
            f"branch left its base at: {stderr or 'git said nothing'}"
        ))
    if sha in shallow:
        # A boundary commit's parents are hidden, so a better merge base may lie beyond it.
        return ForkPoint(needs_history=True, reason=(
            f"the merge base of {base_tip[:12]} and {head[:12]} is a shallow boundary of the "
            f"review clone, so an older fork point may be hidden behind it"
        ))
    if sha == head:
        return ForkPoint(reason=(
            f"{head[:12]} is already contained in {base_tip[:12]}, so the branch has no "
            f"change of its own to review"
        ))
    return ForkPoint(sha=sha)


async def _shallow_boundaries(repo_dir: Path) -> frozenset[str]:
    """The commits whose parents this clone does not hold. Empty for a complete history."""
    rc, stdout, _ = await run_git(repo_dir, "rev-parse", "--git-path", "shallow")
    if rc != 0 or not stdout.strip():
        return frozenset()
    path = Path(stdout.strip())
    if not path.is_absolute():
        path = repo_dir / path
    try:
        text = path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return frozenset()
    return frozenset(line.strip() for line in text.splitlines() if line.strip())
