"""What a branch sweep reports and what it answers: one branch, one merge, the pass's counts.

The types of ``branches.sync_branches``, kept in a module of their own so the statement that writes a
branch and the rules that decide whether it needs writing stay together in ``branches`` without the
plain data around them. ``branches`` re-exports them: every caller names them there.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE, MERGE_KIND_MERGE

__all__ = ["BranchSpec", "MergeSpec", "SyncStats"]


@dataclass
class BranchSpec:
    """One branch as the git sweep saw it."""

    name: str
    tip_sha: str = ""
    #: When the tip commit was made (ISO-8601, UTC). Empty = the sweep could not
    #: read it, which the activity window treats as unknown rather than as old.
    tip_committed_at: str = ""
    status: str = BRANCH_STATUS_ACTIVE
    parent: str = ""
    parent_inferred: bool = True
    is_default: bool = False
    #: This branch is what the base graph describes (see ``branch_row``).
    is_base: bool = False
    #: The merge request whose head this line carries, or 0 for an ordinary branch (ADR-181).
    merge_request: int = 0
    #: The tip the sweep saw strictly ahead of the default this pass, and when; empty when not seen
    #: ahead, and then the stored one is kept (see ``UPSERT_BRANCHES``).
    own_work_sha: str = ""
    own_work_seen_at: str = ""
    #: The sweep's merge verdict (`MERGE_PROOF_*`); empty when not judged this pass.
    merge_proof: str = ""
    #: How the tip moved since the graph's last one (`TIP_MOVE_*`); empty when not judged. Only
    #: ``rewritten`` opens a new epoch of the line's journal (see ``UPSERT_BRANCHES``).
    tip_move: str = ""
    parent_unknown: str = ""


@dataclass
class MergeSpec:
    """One observed merge, from the forge or from history."""

    source: str
    target: str
    merge_commit_sha: str = ""
    kind: str = MERGE_KIND_MERGE


@dataclass
class SyncStats:
    """What the sweep did. ``refused`` is set instead of doing anything."""

    branches_upserted: int = 0
    #: Branches the report named and the graph already agreed with. Counted separately from
    #: ``branches_upserted`` because a sweep that wrote nothing and a sweep that saw nothing
    #: are opposite facts — and after this rewrite the first is the ordinary hourly case.
    branches_unchanged: int = 0
    #: Parent edges removed because the sweep named the branch with NO parent. Counted
    #: apart from `edges_written`: a deletion is not a write, and this is the number that
    #: explains a drop in `cycles_after_write` — the two are read together or neither
    #: means anything.
    parent_edges_cleared: int = 0
    edges_written: int = 0
    marked_deleted: int = 0
    #: Entries whose anchor was moved onto a merge commit after a squash/rebase.
    reanchored: int = 0
    #: Branches the sweep no longer saw. Named, not just counted: their graph
    #: overlays describe a state that is either in the base now (merged) or
    #: abandoned (deleted), and either way must be torn down (ADR-061 §12).
    #: A count cannot say which.
    vanished: list[str] = field(default_factory=list)
    #: Branches left sitting on a parent loop, asked of the GRAPH after the write rather than
    #: computed from what the sweep meant to write. A loop costs both its members the default
    #: branch's knowledge and gives each the other's, so a pass that leaves one has not
    #: succeeded however many branches it wrote.
    cycles_after_write: int = 0
    refused: str = ""
    #: Branches the graph knows and the report did not name that were NOT marked deleted,
    #: because the caller said its clone could not vouch for them (ADR-167). Counted, because a
    #: pass that deferred a hundred deletions and a pass with nothing to delete otherwise both
    #: read ``marked_deleted: 0``.
    deletions_deferred: int = 0
