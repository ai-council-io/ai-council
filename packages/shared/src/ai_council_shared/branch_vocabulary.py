"""The words the branch dimension is written in (ADR-061).

These strings cross a service boundary: the sweep in the orchestrator decides
what a merge WAS, graph-service stores it, and the sweep reads branch statuses
back out of ``GetBranches`` to decide what still needs asking about. Keeping the
vocabulary inside either service left the other spelling the same literals by
hand, which is how a rename becomes a silent behaviour change.

Nothing here is a database enum. The values are written into Neo4j properties and
into the JSON payload as-is, so changing one is a data migration, not a rename.
"""

from __future__ import annotations

#: Written by the sync (B1.2) and read by the visibility query.
#:
#: ``merged`` wins over ``deleted``. The ordinary end of a feature branch is
#: "merged, then the branch deleted" — both happened, and recording it as
#: ``deleted`` would archive knowledge that is legitimately visible on the
#: target. ``deleted`` therefore means *deleted without ever being merged*: an
#: abandoned attempt, whose entries are archived (ADR-061 §12).
BRANCH_STATUS_ACTIVE = "active"
BRANCH_STATUS_MERGED = "merged"
BRANCH_STATUS_DELETED = "deleted"

#: A reader asking for EVERY branch, deliberately.
#:
#: Without it, "no branch named" has to mean two different things at once: an
#: analyst who wants the whole picture, and an agent that simply did not say
#: which branch it is on. Both got the default-branch view — silently short for
#: the first, correct for the second. Conflating them is the bug; widening the
#: silent case to show everything would be a worse one, since the reader most
#: likely to say nothing is the one least entitled to the wide view.
#:
#: ``*`` cannot collide with a real branch: ``git check-ref-format`` refuses it
#: in a ref name, so no repository can produce one.
#:
#: This is a RELEVANCE boundary, not a confidentiality one — knowledge lives
#: beside the code it describes, and a reader who can see the repository can see
#: its branches. So the wide view is not gated; it is only made explicit, and
#: every entry it returns names the branch it lives on.
BRANCH_ALL = "*"

#: How the source's work arrived in the target. Not decoration: the anchor
#: repair keys off it (ADR-061 §8), because a squash and a rebase REPLACE the
#: source's commits while an ordinary merge keeps them.
MERGE_KIND_MERGE = "merge"
MERGE_KIND_SQUASH = "squash"
MERGE_KIND_REBASE = "rebase"
#: The target was moved onto the source's commits (`git merge --ff-only`, a push of the moved
#: default): no merge commit, and the source's tip sits on the target's first-parent chain — the
#: shape git also gives a branch the target merely grew out of (D12). Recorded only on evidence
#: that the source carried work of its own before it landed (`own_work_sha`, ADR-061 amendment
#: 2026-10-28). Keeps the source's commits, so it is not a rewriting merge.
MERGE_KIND_FAST_FORWARD = "fast-forward"

#: The branch sweep's verdict on a branch whose tip the default holds on its first-parent chain
#: (`BranchSpec.merge_proof`): UNPROVEN — no own work of it was ever seen, so a fast-forward cannot be
#: told from a branch with no work yet; SETTLED — anything else. Stored as `:Branch.merge_unproven`.
MERGE_PROOF_UNPROVEN = "unproven"
MERGE_PROOF_SETTLED = "settled"

#: How the branch sweep saw a tip move since the graph's last tip of the branch (`BranchSpec.tip_move`,
#: ADR-233 BR-D2): FORWARD — the new tip contains the old; REWRITTEN — git proved it does not (a
#: force-push), which opens a new epoch of the line's journal of observations (`:LineTip`); UNKNOWN —
#: git could not tell (a shallow clone cannot prove a negative, an object the clone never had). Empty —
#: not judged: the tip did not move, or the graph had no tip to compare with.
TIP_MOVE_FORWARD = "forward"
TIP_MOVE_REWRITTEN = "rewritten"
TIP_MOVE_UNKNOWN = "unknown"

#: A cutoff attempt that needs additional commit history.
SHALLOW_HISTORY_REASON = "shallow history:"
