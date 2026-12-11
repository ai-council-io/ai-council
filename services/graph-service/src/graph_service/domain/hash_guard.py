"""Compare-and-set on a stored body — one guard for every governed entry kind.

Moved out of `domain/knowledge.py` when conventions gained the same guard (ADR-148): two copies
of "did the body move since the caller read it" would drift, and the one that drifted would be the
one nobody tested.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HashGuard:
    """Verdict of a compare-and-set check on an entry's body (AF-82).

    ``verified`` is deliberately separate from ``conflict is None``: "nobody asked"
    and "we compared and it matched" are different answers, and only the second one
    may be reported to a caller as a guarantee. Conflating them is how a guard comes
    to be trusted in the cases it never ran.
    """

    conflict: str | None
    verified: bool


def content_hash_guard(*, stored: str, expected: str, subject: str = "entry") -> HashGuard:
    """Refuse a write whose caller read a body that has since moved.

    Observed 2026-08-17: the Stop-hook curation ritual read an entry, spent minutes
    composing a merge, and overwrote an append that landed in between. The merge
    reported success and the entry looked complete — the loss was silent and was found
    only by accident. See AF-82.

    Two cases pass deliberately and neither may claim to have been checked:

    * the caller sent no expectation — every caller today does this, so refusing would
      break all of them;
    * the entry carries no stored hash — it predates ADR-053, so there is nothing to
      compare with. Refusing would make those entries unmergeable forever.

    ``subject`` names what moved in the refusal (``"convention"`` from the convention path), so
    the reader is told which thing to re-read.
    """
    if not expected or not stored:
        return HashGuard(conflict=None, verified=False)
    if stored == expected:
        return HashGuard(conflict=None, verified=True)
    return HashGuard(
        conflict=(
            f"The {subject} changed since you read it — its body is now "
            f"{stored[:12]}…, you sent {expected[:12]}…. Re-read the {subject} and "
            "compose again over the current body, or the newer edit is lost."
        ),
        verified=False,
    )
