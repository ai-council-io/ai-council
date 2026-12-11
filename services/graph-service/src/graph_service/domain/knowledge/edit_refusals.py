"""Why an edit of an existing entry is refused for what the entry holds: deleted, or moved since the caller read it.

Asked twice on ``update_knowledge``: before the write, against the entry as read, and again after a guarded write that
took nothing (defect 5ff834aa) — the second time against the entry as it is now, so the caller gets the same refusal
it would have got had the other edit landed a moment sooner.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from graph_service.domain.hash_guard import HashGuard, content_hash_guard
from graph_service.rows import text


def stored_entry_refusal(existing: dict[str, Any], fqn: str, guard: HashGuard) -> dict[str, Any] | None:
    """Why the stored entry cannot take this update — deleted, or moved since the caller read it."""
    if existing.get("deleted_at"):
        return {
            "error": "Cannot update a deleted entry — restore it first", "fqn": fqn,
            "precondition": "deleted",
        }

    # AF-82, same guard as the merge path. It also closes the MCP tool's own window:
    # ``_compose_append`` reads the body to compose the delta onto it, and can hand the
    # hash it read straight back here — so an append can no longer clobber a write that
    # landed between its read and its write.
    if guard.conflict is not None:
        return {
            "error": guard.conflict,
            "conflict": "content_hash_mismatch",
            "fqn": fqn,
            "current_content_hash": text(existing, "content_hash"),
        }
    return None


def nothing_written(fqn: str, now: dict[str, Any] | None, expected_content_hash: str) -> dict[str, Any]:
    """Why an edit the first read found wrote nothing, judged by what the writer's line reads of it ``now``.

    A guarded write is conditional on the hash the caller proved it read, so a miss is an edit that landed between this
    call's check and its write: the refusal the check gives, with the hash the entry holds now. Deleted meanwhile is
    said as such; anything else — gone, or moved under a caller who sent no hash — is a race, not an absence.
    """
    if now is not None:
        guard = content_hash_guard(stored=text(now, "content_hash"), expected=expected_content_hash)
        refusal = stored_entry_refusal(now, fqn, guard)
        if refusal is not None:
            return refusal
    return {"error": "The entry was deleted or changed while this update ran — read it again", "fqn": fqn, "race": True}


@dataclass(frozen=True)
class PriorRead:
    """What a write was checked against, in two roles that must not blur (HK-7.31, AF-111).

    ``expected`` is the CALLER's own read and is the only proof it read the entry — a provisional draft
    is promoted on this alone. ``composed`` is the version THIS call's read built the body over: it holds
    the compare-and-set and never promotes. One value, because a parameter on `update_knowledge` is a size
    the ratchet refuses to let grow.
    """

    expected: str = ""
    composed: str = ""


def moved_since_the_caller_read(
    before: dict[str, Any] | None, fqn: str, expected_content_hash: str,
) -> dict[str, Any] | None:
    """The refusal of a title-matched write whose caller read an older body, or None — HK-7.31.

    The same refusal the edit road gives, built from the entry as the caller's line reads it: one shape for
    "somebody wrote since you read", whichever road met it. Judged BEFORE the promotion that the write over
    a draft would perform — a refused write that has already promoted leaves a trusted entry holding text
    its reviewer never wrote (defect ae957b1f).
    """
    if not expected_content_hash or before is None:
        return None
    guard = content_hash_guard(stored=text(before, "content_hash"), expected=expected_content_hash)
    return stored_entry_refusal(before, fqn, guard)
