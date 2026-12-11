"""Completing a check the line left before it was read — the rules (KR-14, ADR-195).

## What it does not do

- It reads no git and no graph. Which files changed between the commit a verdict was checked on (P)
  and the commit its line stands on now (F) is the orchestrator's to ask git (it holds the clone);
  what the line holds at F is `claims.symbols_on_line`'s. Both reach here as data
  (`claim_measuring.complete_pending_checks`).
- It does not measure a symbol whose file changed between P and F, even when the symbol itself did
  not: git answers by file, and a file is the smallest unit whose sameness proves a fingerprint. Such
  an identity stays unknown, and the sweep asks about it — the carry (KR-12) when nothing the verdict
  read is among it, the model otherwise.
- It does not measure a symbol the line no longer holds or never measured at F: unknown is not gone.
- It never touches what the check already knew. A fingerprint read at P stays the one read at P,
  even where the line has moved since — whether that code moved is the sweep's to say, not this.
- It does not move the check's commit: the fingerprints it fills hold at P and at F alike, and the
  rest of the check is P's. So it never sets or lifts a mark — the order of the code and the entry
  decides «outdated», and neither changes (`plan_measure` refuses if one ever would).

## What it does

A verdict answered at P but recorded after the line moved to F names its code with
`UNKNOWN_FINGERPRINT`. A symbol's fingerprint is a function of its file's text, so for every file git
says did not change between P and F, the fingerprint at F IS the one at P (`measured_check`). The
completion is written as one `change` delta of tier `measured` (`plan_measure`): the same verdict,
the same provenance, only the check filled. A quote the worker placed (KR-13) in an unchanged file is
placed at F and joins the check, as it would have at P.

`awaiting_comparison` is the other half: the state a position with an unfinished check is raised
under spells its unknown identities as unknown, so it is never the state an answered request was
raised on (`claim_reviews._own_request`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ai_council_shared.agent_job_contract import TIER_MEASURED

from graph_service.domain.claims import UNKNOWN_FINGERPRINT, ClaimOp, CodeCheck, content_of, is_outdated

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from graph_service.domain.claims import LineSymbol, StoredClaim

#: How an unknown fingerprint reads inside a position's ``verified_fingerprints`` — the JSON of a sorted
#: map (`claims._content_state`) — so a statement can find the positions with one.
UNKNOWN_IN_JSON = ': ""'


@dataclass(frozen=True)
class Measurement:
    """A check completed from what did not change: the check as it now stands, the identities that got
    their fingerprint and those still unknown, and what became of the verdict's placed quotes."""

    check: CodeCheck
    measured: tuple[str, ...] = ()
    still_pending: tuple[str, ...] = ()
    grounds_placed: int = 0
    grounds_unanchored: int = 0


def pending_identities(check: CodeCheck) -> tuple[str, ...]:
    """The identities of ``check`` whose code was never compared — sorted."""
    return tuple(sorted(i for i, fingerprint in check.fingerprints.items() if fingerprint == UNKNOWN_FINGERPRINT))


def awaiting_comparison(check: CodeCheck, now_code: Mapping[str, str | None]) -> dict[str, str | None]:
    """The line's code as a request about ``check`` is keyed by: what the check never compared is
    spelled unknown, whatever the line holds there now."""
    return {**now_code, **dict.fromkeys(pending_identities(check), UNKNOWN_FINGERPRINT)}


def measured_check(
    check: CodeCheck,
    symbols: Mapping[str, LineSymbol],
    changed: Collection[str],
    ground_holders: Sequence[LineSymbol | None] = (),
) -> Measurement:
    """``check`` completed from the line at F: each unknown identity whose symbol F holds, measured, in
    a file not in ``changed`` takes its fingerprint there; and each placed quote whose holder lies in
    such a file joins the check (KR-13) — counted unanchored otherwise.

    ``symbols`` — `claims.symbols_on_line` at F for the check's identities; ``changed`` — the paths that
    changed between P and F, as the graph spells them; ``ground_holders`` — per placed quote, the symbol
    or file measured whole that holds its line at F, or None.
    """
    fingerprints = dict(check.fingerprints)
    measured = []
    for identity in pending_identities(check):
        symbol = symbols.get(identity)
        if symbol is not None and symbol.fingerprint and symbol.file_path not in changed:
            fingerprints[identity] = symbol.fingerprint
            measured.append(identity)
    placed = [h for h in ground_holders if h is not None and h.fingerprint and h.file_path not in changed]
    for holder in placed:
        if fingerprints.get(holder.identity, UNKNOWN_FINGERPRINT) == UNKNOWN_FINGERPRINT:
            fingerprints[holder.identity] = str(holder.fingerprint)
    done = replace(check, fingerprints=dict(sorted(fingerprints.items())))
    return Measurement(
        check=done, measured=tuple(measured), still_pending=pending_identities(done),
        grounds_placed=len(placed), grounds_unanchored=len(ground_holders) - len(placed),
    )


def plan_measure(claim: StoredClaim, measurement: Measurement, *, to_sha: str, request_fqn: str) -> ClaimOp | str:
    """The operation that writes ``claim``'s completed check, or why there is none.

    The same verdict, so the same provenance; ``request_fqn`` — the answered request the verdict came
    from, for the journal ("" when none is known). Nothing filled, nothing to write: the position stays
    pending, and the sweep asks.
    """
    if measurement.check == claim.check:
        return "every file the check names changed between the two commits — nothing could be measured"
    content = replace(content_of(claim), check=measurement.check)
    if is_outdated(content) != is_outdated(content_of(claim)):
        return "completed, the verdict's mark would change — a mark is the model's to set"
    return ClaimOp(
        op="change", entry_fqn=claim.entry_fqn, entry_hash_read=claim.entry_hash,
        claim_hash_read=claim.state_hash, content=content, provenance=claim.provenance,
        verdict={"measured": {
            "from": claim.check.commit, "to": to_sha, "measured": list(measurement.measured),
            "still_pending": list(measurement.still_pending), "grounds_placed": measurement.grounds_placed,
        }},
        tier=TIER_MEASURED, request_fqn=request_fqn,
    )
