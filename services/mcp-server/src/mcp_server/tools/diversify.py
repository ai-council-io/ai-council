"""Spread a search page across files instead of letting one file own it (AM-4.3).

One file with forty matching entities eats a whole page, and the caller never learns
that eleven other files also matched. `grep_code` already caps matches per file and
reports the suppressed count as `total="N"`; entity search had no cap at all.

## The backfill is what makes a cap worth having

Capping alone shrinks the page: cap 3 across four groups returns 12 rows where the caller
asked for 20, so the cap has spent recall to buy spread. So selection runs in two passes —
every group gets its share first, then the remainder is refilled from groups that still
have candidates. The page stays full AND covers more files. Without the second pass,
"diversification" is truncation with extra steps.

## Order is never reshuffled

AM-4.2 gave the lexical search a relevance rank so results arrive most-relevant-first.
This selects a SUBSET and preserves the incoming order, which matters for the same reason
the rank does: the entity the caller literally named must stay on top. A diversifier that
reordered rows would undo the guarantee the rank was added to provide.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, TypeVar

T = TypeVar("T")

__all__ = ["diversify", "group_key_for_entity", "ENTITY_PER_GROUP_CAP", "OVERFETCH_FACTOR"]

#: How many entities from one file may occupy a page before the rest are held back.
#: Three is enough to show that a file is the locus of a match without letting it
#: crowd out every other file. Mirrors `grep_code`'s per-file cap in spirit, which
#: defaults to 10 for text matches — entity hits are coarser, so the cap is tighter.
ENTITY_PER_GROUP_CAP = 3

#: Backfill can only redistribute rows it was given. Asking the server for `limit`
#: rows and then diversifying would leave the page short whenever the top `limit`
#: rows come from few files — precisely the case the cap exists for. So the caller
#: over-fetches and diversifies down to `limit`.
OVERFETCH_FACTOR = 3


def diversify(
    items: Sequence[T],
    group_of: Callable[[T], str],
    cap: int = ENTITY_PER_GROUP_CAP,
    limit: int = 20,
) -> tuple[list[T], int]:
    """Select at most ``limit`` items, at most ``cap`` per group, backfilling the rest.

    Returns ``(kept, suppressed)`` where ``suppressed`` counts items held back BY THE
    CAP — not items that simply did not fit the caller's ``limit``. The distinction is
    the whole point of reporting it: "this file had more" is actionable, while "you
    asked for ten" is not news.

    ``cap <= 0`` disables the cap, matching `grep_code`'s `max_matches_per_file=0`.
    An empty group key means the item is ungrouped and never capped: an entity with no
    file — a Directory, a Technology — is not a concentration in one place, and lumping
    every such entity under one key would cap unrelated results against each other.
    """
    if not items or limit <= 0:
        return [], 0

    # Pass one — admission by spread: every group offers up to `cap` rows, in arrival
    # order. Nothing is truncated to `limit` yet, because how many rows exist is the
    # limit's business and which rows go first is the cap's.
    first_helping: list[T] = []
    held: list[T] = []
    seen_per_group: dict[str, int] = {}
    for item in items:
        group = group_of(item) or ""
        if cap > 0 and group:
            count = seen_per_group.get(group, 0)
            if count >= cap:
                held.append(item)
                continue
            seen_per_group[group] = count + 1
        first_helping.append(item)

    # Pass two — backfill: the page is filled to `limit` from what the cap held back,
    # still in arrival order, so a second helping never jumps ahead of a first one.
    kept = first_helping[:limit]
    room = limit - len(kept)
    used_from_held = held[:room] if room > 0 else []
    kept.extend(used_from_held)

    # `suppressed` counts only what the CAP kept out of the final page. Rows that lost
    # their slot to the caller's own `limit` are not suppressed — "you asked for ten" is
    # not news, while "this file had more" is something the caller can act on.
    return kept, len(held) - len(used_from_held)


def group_key_for_entity(entity: dict[str, Any]) -> str:
    """What counts as "the same place" for a code entity.

    The file it is defined in, when known. Otherwise the FQN's container — the part
    before the last separator — so a class and its methods group together even when
    neither row carries a path. Returns ``""`` when there is no container to speak of,
    which `diversify` reads as "never cap this".
    """
    file_path = entity.get("file_path")
    if file_path:
        return str(file_path)

    fqn = str(entity.get("fqn") or "")
    if not fqn:
        return ""
    # FQNs use `/` for the type prefix and `.` inside the dotted path
    # (`python_class/ai-council.pkg.mod.Thing`), so the container is whatever precedes
    # the last dot — falling back to the path segment when there is no dot.
    head, sep, _tail = fqn.rpartition(".")
    if sep and head:
        return head
    head, sep, _tail = fqn.rpartition("/")
    return head if sep and head else ""
