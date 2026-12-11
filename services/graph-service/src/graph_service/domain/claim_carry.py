"""A code verdict holds while what it read holds — the rules the sweep carries it by (KR-12, ADR-195).

## What it does not do

- It does not see a move outside its position's check, as the sweep does not: a verdict whose claim
  rests on code the check never held (a value set in another module, a caller nobody named) is
  carried while that code moves. The holdout below measures how often that costs a wrong answer.
  Since KR-13 the check also holds the symbol each placed quote lies in (`claim_application`), so a
  move of code the verdict QUOTED is seen and offered here — and the quote is read again. Still
  unseen: a quote at the module level of a parsed file, or one recorded by a worker older than KR-13
  (counted on the request as ``grounds_unanchored``).
- It does not check a quote itself. Whether every quote of a ``code`` or ``diff`` ground is still in
  the code at the new commit is the orchestrator's to read (it holds the clone); what reaches here is
  its finding (`claim_carrying.carry_claim_reviews`). Grounds of other sources — the entry, a related
  entry — are not re-read: the entry's text is held by compare-and-set on its hash, a related
  entry's is not held at all.
- It does not carry a borrowed position (detection 2), a divergence found on older code that the
  line's code caught up with, work that has not landed, the old base, or a pair: those are asked
  again by the model. Which REASON is carried — `code_changed` alone — is the sweep's to judge
  (`claim_reviews._own_request`), before this rule.
- The holdout measures agreement with a NOISY reference: the reviewer asked twice on unmoved code was
  never measured, and two independent answers at 91 % «holds» agree by chance 81.6 % of the time
  (KR-10, `knowledge/decision/81f0a3de97cd4478be5ec48a11b57751`). A high agreement says the carry
  answers as the reviewer would, not that both are right.
- The floor is a constant, not a measurement: on the flow before KR-7 (KR-10's population, 88.6 %)
  it pauses carrying; on today's flow it is expected to hold. Raise it here, in one place.

## What it does

A verdict of a code task is a set of facts: the symbols it read (`checked_symbols`, with their
fingerprints in the position's check) and the code it quoted word for word (its ``code``/``diff``
grounds). While none of the symbols it read moved, its quotes are in the code and the entry's text is
the same, the verdict holds by construction: the model is the source of facts, the system the judge.
A shift of the position's code outside what the verdict read is then a CANDIDATE (`carry_candidate`):
the sweep marks the request it raises, the orchestrator reads the quotes, and the verdict is written
again on the new commit (`plan_carry`) — one journal row of tier `carry`, no model, no lease, no budget.

Quality is held by the mechanism, not by a measurement once: one candidate in `CARRY_HOLDOUT_EVERY`
(chosen by the request's key, so the same state always answers the same) goes to the model as an
ordinary code task — a HOLDOUT — and its answer is compared with the verdict it would have carried
(`still_holds_of`). Over the project's last `CARRY_AGREEMENT_WINDOW` answered holdouts, an agreement
under `CARRY_AGREEMENT_FLOOR` pauses carrying (`carry_paused`) until the window recovers.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from ai_council_shared.agent_job_contract import TIER_CARRY

from graph_service.domain.claims import (
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Ground,
    StoredClaim,
    code_checks_kind,
    content_of,
    is_outdated,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from graph_service.repository import Neo4jRepository

#: One carryable shift in this many goes to the model as a holdout.
CARRY_HOLDOUT_EVERY: Final = 10
#: The project's last answered holdouts the agreement is read over.
CARRY_AGREEMENT_WINDOW: Final = 100
#: Fewer answered holdouts than this judge nothing: a share of too few is no measurement.
CARRY_MEASURABLE_AT: Final = 40
#: Under this agreement carrying pauses. 88.6 % — KR-10's measurement on the flow before KR-7, where
#: two thirds of the pairs were decisions and all five disagreements were in them — pauses it; the
#: chance agreement of two answers at that flow's 91 % «holds» is 81.6 %.
CARRY_AGREEMENT_FLOOR: Final = 0.90
#: Candidates one pass carries for one project — the old base's own bound (`OLD_BASE_ENTRIES_PER_PASS`).
CARRY_CANDIDATES_PER_PASS: Final = 2_500

#: Why a request about a carried state was closed rather than reviewed — what a person reads on it.
CAUSE_CARRIED: Final = (
    "the verdict was carried to this commit by the sweep: nothing it read moved and its quotes are "
    "still in the code (KR-12)"
)
#: What a request's ``carry`` says: a shift the sweep may carry, one sent to the model to compare
#: (a holdout), one carried, and one whose carry was refused (the model answers it as any other).
CARRY_CANDIDATE: Final = "candidate"
CARRY_HOLDOUT: Final = "holdout"
CARRY_CARRIED: Final = "carried"
CARRY_REFUSED: Final = "refused"

#: The sources whose quotes are in the code — what a carry reads again at the new commit.
CODE_GROUND_SOURCES: Final = frozenset({"code", "diff"})


@dataclass(frozen=True)
class CarryCandidate:
    """A shift a verdict may be carried over: what moved outside it, and the quotes to read again."""

    moved_outside: tuple[str, ...]
    grounds: tuple[Ground, ...]


def carry_refusal(claim: StoredClaim, now_code: Mapping[str, str | None]) -> str:
    """Why ``claim``'s verdict cannot be carried onto the code ``now_code`` describes, or "" when it can.

    ``now_code`` is the line's code for the position's identities (`claims.fingerprints_on_line`):
    an identity absent from it is gone, one mapped to None is unmeasured — both moved.
    """
    if not claim.kind or not code_checks_kind(claim.kind) or not claim.checked_symbols:
        return "no code verdict read anything on this position — the first check is never carried"
    moved_read = sorted(set(moved_identities(claim.check, now_code)) & set(claim.checked_symbols))
    if moved_read:
        return f"code the verdict read moved: {', '.join(moved_read)}"
    if claim.grounds_cut:
        return "some of the verdict's grounds were not kept, so they cannot all be read again"
    if not code_grounds(claim):
        return "the verdict quoted no code, so nothing shows it still stands on this code"
    return ""


def carry_candidate(claim: StoredClaim, now_code: Mapping[str, str | None]) -> CarryCandidate | None:
    """The shift of ``claim``'s code to ``now_code`` a verdict may be carried over, or None (KR-12)."""
    if carry_refusal(claim, now_code):
        return None
    moved = tuple(sorted(moved_identities(claim.check, now_code)))
    return CarryCandidate(moved_outside=moved, grounds=code_grounds(claim))


def moved_identities(check: CodeCheck, now_code: Mapping[str, str | None]) -> list[str]:
    """The identities of ``check`` whose code ``now_code`` holds otherwise — gone, unmeasured, never
    compared at the check, or another fingerprint: the one meaning of «moved» the carry and the
    sweep's git confirmation share (KR-17).

    What it cannot tell: a move of the GRAPH from a move of the code. ``now_code`` is read from the
    graph, and a graph read while it is written (a reanalysis, an overlay recompute) or holding a
    stub's mark on a real node answers «moved» for code no commit touched — the blind spot KR-12
    named here. It is closed one step later, not in this function: the sweep asks git which files
    changed between the two commits and closes a raise whose moved code lies only in unchanged files,
    and the carry takes such identities at their checked fingerprint (`claim_confirm`).
    """
    return [i for i, fingerprint in check.fingerprints.items() if now_code.get(i) != fingerprint]


def code_grounds(claim: StoredClaim) -> tuple[Ground, ...]:
    """The verdict's quotes of the code — what a carry reads again at the new commit."""
    return tuple(g for g in claim.grounds if g.source in CODE_GROUND_SOURCES and g.quote.strip())


def holdout(key: str) -> bool:
    """Whether the shift a request is keyed by goes to the model as a holdout — one in
    `CARRY_HOLDOUT_EVERY`, the same answer for the same state every time."""
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest(), 16) % CARRY_HOLDOUT_EVERY == 0


def carried_content(
    claim: StoredClaim, now_code: Mapping[str, str | None], checkout: str, committed_at: str,
) -> ClaimContent:
    """``claim``'s content on the new commit: the check moved to ``checkout`` with the code there, and
    nothing else — the kind, every mark, what the verdict read and its grounds stay as found."""
    fingerprints = {i: fp for i in claim.check.fingerprints if (fp := now_code.get(i)) is not None}
    check = CodeCheck(commit=checkout, fingerprints=fingerprints, unresolved_names=claim.check.unresolved_names)
    return replace(content_of(claim), check=check, code_committed_at=committed_at)


def plan_carry(
    claim: StoredClaim, request_fqn: str, now_code: Mapping[str, str | None], checkout: str, committed_at: str,
) -> ClaimOp | str:
    """The operation that carries ``claim``'s verdict to ``checkout``, or why it is not carried.

    The same verdict, so the same provenance: the review run and the model that gave it. A carry
    never sets or lifts a mark — the order of the code and the entry decides «outdated», and a commit
    on the other side of the entry would flip it; such a carry is refused, and the model asks.
    """
    refusal = carry_refusal(claim, now_code)
    if refusal:
        return refusal
    content = carried_content(claim, now_code, checkout, committed_at)
    if is_outdated(content) != is_outdated(content_of(claim)):
        return "carried to this commit, the verdict's mark would change — a mark is the model's to set"
    return ClaimOp(
        op="change", entry_fqn=claim.entry_fqn, entry_hash_read=claim.entry_hash,
        claim_hash_read=claim.state_hash, content=content, provenance=claim.provenance,
        verdict={"carried": {
            "from": claim.check.commit, "to": checkout,
            "moved_outside": sorted(moved_identities(claim.check, now_code)), "grounds_found": len(code_grounds(claim)),
        }},
        tier=TIER_CARRY, request_fqn=request_fqn,
        evidence=tuple({"source": g.source, "ref": g.ref, "quote": g.quote} for g in claim.grounds),
    )


def still_holds_of(answer_json: str) -> str:
    """A code task's answer as a holdout compares it: ``yes`` or ``no`` — "" for anything else
    (`not_checkable`, a pair's answer, no answer, text that is not an answer)."""
    try:
        answer = json.loads(answer_json) if answer_json else {}
    except ValueError:
        return ""
    held = answer.get("still_holds") if isinstance(answer, dict) else None
    return held if held in ("yes", "no") else ""


@dataclass(frozen=True)
class CarryAgreement:
    """The project's last answered holdouts (at most `CARRY_AGREEMENT_WINDOW`), and how many of them
    the model answered as the carry would have."""

    answered: int = 0
    agreed: int = 0


def agreement_share(agreement: CarryAgreement) -> float | None:
    """The share of holdouts that agreed — None while fewer than `CARRY_MEASURABLE_AT` were answered."""
    if agreement.answered < CARRY_MEASURABLE_AT:
        return None
    return agreement.agreed / agreement.answered


def carry_paused(agreement: CarryAgreement) -> bool:
    """Carrying stops in a project whose measurable agreement is under the floor — the one rule the
    sweep marks by and the panel reads."""
    share = agreement_share(agreement)
    return share is not None and share < CARRY_AGREEMENT_FLOOR


#: Each project's last answered holdouts, newest first. ``carry_agreed`` is written only when a
#: holdout's answer is recorded (`claim_review_queue.ANSWER_CYPHER`), in the statement that writes its
#: ``answered_at`` — so an answered holdout is found by `(project_id, carry, answered_at)` and taken in that
#: index's order, the newest `CARRY_AGREEMENT_WINDOW` and no more. Found by project and status, as until KR-40,
#: every request the project ever had was read for a hundred of them. The ORDER BY names every property of the
#: index, in its order: the first two are fixed by the lookup, so it orders as `answered_at DESC` alone would, and
#: only that spelling lets the planner take the index's order and stop at the window — ordered by `answered_at`
#: alone it sorted all the project's answered holdouts (1 528 read for 200 in the plan gate, 2026-11-12).
CARRY_AGREEMENT_CYPHER = """
// claim-carry:agreement
UNWIND $pids AS pid
CALL (pid) {
    MATCH (r:ClaimReviewRequest)
    USING INDEX SEEK r:ClaimReviewRequest(project_id, carry, answered_at)
    WHERE r.project_id = pid AND r.carry = $holdout AND r.answered_at IS NOT NULL AND r.carry_agreed IS NOT NULL
    WITH r ORDER BY r.project_id DESC, r.carry DESC, r.answered_at DESC LIMIT $window
    RETURN count(r) AS answered, count(CASE WHEN r.carry_agreed = 'true' THEN 1 END) AS agreed
}
RETURN pid AS project_id, answered, agreed
"""


async def carry_agreements(repo: Neo4jRepository, project_ids: Collection[str]) -> dict[str, CarryAgreement]:
    """Each project's `CarryAgreement`, in one statement — what the sweep marks by and the panel shows."""
    if not project_ids:
        return {}
    rows = await repo.query(
        CARRY_AGREEMENT_CYPHER, pids=sorted(project_ids), holdout=CARRY_HOLDOUT, window=CARRY_AGREEMENT_WINDOW,
    )
    return {
        str(row["project_id"]): CarryAgreement(answered=int(row["answered"] or 0), agreed=int(row["agreed"] or 0))
        for row in rows
    }
