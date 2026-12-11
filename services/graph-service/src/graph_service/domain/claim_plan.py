"""What one answered knowledge-review verdict becomes on its line — operations, or why there are none — and why an
entry refuses a verdict (ADR-195 §6, R-KR-23).

Shared by the applier (`claim_application`, which plans code and pair verdicts) and the conflict step
(`claim_revision_conflicts`, which plans a verdict on two texts of one entry): the conflict step cannot import the
applier, which imports it.

What it does NOT do: plan anything itself, or read the graph — the entry is handed in as the line reads it now.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from graph_service.domain.claim_reviews import APPLICATION_REFUSED, APPLICATION_STALE

if TYPE_CHECKING:
    from graph_service.domain.claim_line_text import EntryNow
    from graph_service.domain.claims import ClaimOp

CAUSE_NOTHING_TO_MARK = "nothing to mark: the reviewer found the entry holds, or the two stand alongside"


@dataclass(frozen=True)
class Plan:
    """What one verdict becomes — operations, or why there are none."""

    ops: tuple[ClaimOp, ...] = ()
    state: str = ""
    cause: str = ""


def entry_refusal(entry: EntryNow | None, read_hash: str) -> Plan | None:
    """Why a verdict cannot be applied to this entry as it is now — None when it can."""
    if entry is None:
        return Plan(state=APPLICATION_REFUSED, cause="the entry no longer exists")
    if not entry.reviewable:
        return Plan(
            state=APPLICATION_REFUSED,
            cause="the entry is deleted, archived, provisional or a draft — delivery shows it to nobody",
        )
    if entry.content_hash != read_hash:
        return Plan(
            state=APPLICATION_STALE,
            cause="an entry was edited after the reviewer read it; the verdict is about another text (R-KR-23)",
        )
    return None
