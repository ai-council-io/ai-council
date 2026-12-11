"""What the Read hook was handed, and what it says it did with that (AM-2.3.c, Lever 4).

The access aggregate only saw MCP tool calls, so an entry reaching an agent through
the Read hook — the context hook fetching `context-for-path` and injecting the result —
looked unread. In normal work that is the LARGER channel for conventions and
knowledge, so the aggregate was under-counting precisely the deliveries the product
exists to make.

## Why the server records this and the hook does not

* **One copy of the rule.** Identifiers are sanitised per AM-2.2, and that rule is
  Python with tests behind it. Hashing in bash would put a second copy in a language
  with no tests, and two copies of a security rule drift apart.
* **The client does not need to be trusted, or even involved.** The server produced
  the payload, so it already knows what it sent.
* **It matches how tool calls are counted** — at the boundary, on what was RETURNED.

The imprecision is stated rather than hidden: this counts what was DELIVERED to the
hook, and the hook can still fail to inject it (a formatter crash, which AM-1.6.b-1
made visible). `mcp_tool_call` counts the same way, so both sources mean the same
thing — which matters more for a sum than either being individually perfect.

## Everything here runs on the hook's critical path

The context hook waits for this route on every Read, so nothing in this module may raise
and nothing may be slow. `delivered_identifiers_from_context` is therefore total: it
takes any object and returns a list, and a malformed payload yields an empty one
rather than an exception that would turn a telemetry detail into a broken editing
session.

## The other direction: what a client posts back

`knowledge_rendered` is the hook's own report of what it RENDERED, and it names the
entries by FQN. Its identifiers therefore arrive as text a client typed, which is the
one case the "one copy of the rule" argument above cuts the other way: the rule stays
here, in Python with tests, and `sanitise_client_payload` applies it to the inbound
payload at the `/hook-events` route — the single door every client hook event comes
through. The hook sends raw and knows nothing about hashing.

## What this module deliberately does NOT hold

The event type's name. This module used to carry a `DELIVERY_EVENT_TYPE` constant
whose docstring said the rollup read it — the rollup read its own copy, and the
constant had no reader at all (AF-26). api-gateway sends the proto enum value, so
the persisted STRING is none of its business: it belongs to telemetry-service's
storage vocabulary, defined once in `ai_council_shared.hook_events`.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ai_council_shared.hook_events import identifier_keys_for
from ai_council_shared.telemetry.identifiers import (
    MAX_IDENTIFIERS_PER_EVENT,
    safe_identifier,
)

__all__ = [
    "Delivered",
    "delivered_identifiers_from_context",
    "sanitise_client_payload",
]

#: Sections of the context payload that carry things worth counting. `entity` and
#: `smells` are deliberately absent: those name code, and a code FQN embeds a path,
#: which never reaches telemetry in any form.
_COUNTED_SECTIONS = ("knowledge", "conventions", "project_conventions")


class Delivered(NamedTuple):
    """What a context response handed over, and how much of it said why.

    Two lists rather than two functions, because they must agree on the same dedup and the
    same cap: a second independent pass over the payload is how a subset stops being a
    subset, and this one exists to be divided by the first.
    """

    #: Every identifier this response delivered.
    identifiers: list[str]
    #: The subset that arrived carrying the anchor that matched — the reason a reader can
    #: see. A strict subset of :attr:`identifiers`, in the same order.
    addressed: list[str]
    #: What KIND each delivered identifier is — ``knowledge`` or ``convention`` — in the same
    #: order and the same length as :attr:`identifiers`.
    #:
    #: One field rather than two lists, so a reader cannot hold a subset that has drifted out
    #: of step with the whole. Recorded because mixing the kinds in one field has now produced
    #: a wrong number twice in one day, in two different readers: `candidates` was compared
    #: against `delivered` and read as under-counting (it counts knowledge; `delivered` counts
    #: both), and session 0d's impression labelling scored 221 convention impressions as
    #: "never seen" because its matcher looks for `[Knowledge/…]` and a convention renders as
    #: `[MUST] …` — which moved a measured effect from 12.6 to 2.5 points of spread.
    #:
    #: Two readers, two different wrong answers, same cause. So the kinds are separated where
    #: they are written, not in each reader: there will be more readers, and each will get it
    #: wrong its own way.
    kinds: list[str]
    #: How many KNOWLEDGE entries were eligible before the delivery's limit chose among them. Larger
    #: than the delivered count means entries were passed over; equal means the limit was
    #: not binding. Zero when the response carried no knowledge at all.
    #:
    #: Recorded because a ranking cannot be learned from its winners. Measured on this base
    #: 2026-08-23: on 769 of 7 933 entities the limit selects, discarding 3 874 eligible
    #: entries, and nothing anywhere said it had happened.
    #:
    #: Knowledge only — conventions have their own budget and their own omission list. Never
    #: compare it against ``len(identifiers)``, which counts both kinds; that is exactly the
    #: misreading the ``kinds`` field above exists to end.
    candidates: int
    #: The KNOWLEDGE entries this response HELD BACK — the reader's own hook said it already
    #: holds them whole, so graph-service sent their addresses in place of their bodies
    #: (ADR-157, KC-0.1). Disjoint from :attr:`identifiers` by construction, and that separation
    #: is load-bearing twice over: `knowledge_access_daily` counts one impression per identifier
    #: in `delivered`, and an entry nobody was handed is not an impression; and a held address
    #: counted as delivered would re-stamp the ledger every turn, so the entry would be
    #: suppressed for good by the very notice that exists to give the reader a way back.
    #:
    #: Recorded because the feed is an administrator's only view of a delivery and showed these
    #: as a subtraction nobody could name — `candidates: 4` over two addresses, with the other
    #: two mentioned nowhere. Measured over the week to 2026-10-15: 2.40 entries held back per
    #: file touch, 8 475 in all, on 60 % of deliveries.
    withheld: list[str]


#: Where graph-service puts the entries it held back: one row per entry, carrying `fqn`,
#: `title` and `type` and deliberately NO `content` (`redelivery._ADDRESS_FIELDS`).
_WITHHELD_SECTION = "withheld"


def delivered_identifiers_from_context(payload: Any) -> Delivered:  # noqa: ANN401
    """Safe identifiers for whatever this context response delivered, and which were addressed.

    Total by construction — see the module docstring. Deduplicated and bounded the
    same way the tool path is, so one large context cannot flood an event.

    ``addressed`` is recorded because of what a delivery record is FOR. It is the evidence
    a weighting rule would learn from, and without this field that rule cannot tell the two
    apart:

    * the link is wrong — the entry has nothing to do with this code, and should weaken;
    * the link is right and the DELIVERY was mute — the entry arrived saying nothing about
      what it had to do with the work, and was skipped.

    Measured 2026-08-23 across three sessions on one question: the second case is what
    happened to all of us, all night, with the answer already in context. A rule blind to
    the difference would have punished the correct links for the channel's failure — it
    would learn from precisely our mistake and make it permanent. (Split named by session
    0d; the mute-delivery half is what ``matched_by`` now fixes.)

    No count is derived here. The raw pair goes to telemetry and the ratio is computed where
    it is read, because a ratio cannot be re-divided once it is stored.
    """
    if not isinstance(payload, dict):
        return Delivered([], [], [], 0, [])

    out: list[str] = []
    addressed: list[str] = []
    kinds: list[str] = []
    seen: set[str] = set()
    # Same on every row of one delivery — read once rather than summed, because it counts
    # the CHOICE SET, and adding it up across rows would count the same set five times.
    candidates = 0
    for section in _COUNTED_SECTIONS:
        items = payload.get(section)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            identifier = safe_identifier(str(item.get("fqn", "")))
            if identifier and identifier not in seen:
                seen.add(identifier)
                out.append(identifier)
                kinds.append("knowledge" if section == "knowledge" else "convention")
                if any(item.get("matched_by") or []):
                    addressed.append(identifier)
                candidates = max(candidates, int(item.get("candidates") or 0))
                if len(out) >= MAX_IDENTIFIERS_PER_EVENT:
                    break
        if len(out) >= MAX_IDENTIFIERS_PER_EVENT:
            break
    return Delivered(out, addressed, kinds, candidates, _withheld_identifiers(payload))


def _withheld_identifiers(payload: dict[str, Any]) -> list[str]:
    """What this answer held back, as safe identifiers.

    Its OWN budget rather than the one the delivered lists spend: the two lists are disjoint
    and answer different questions, so a wide delivery would otherwise silence the held-back
    half entirely — and that half is the one nothing else in the row can name. Capped all the
    same, because one response may not flood a partition.

    Total, like everything in this module: this runs on the hook's critical path for every
    Read, so a row that is not a dict is skipped rather than raised over.
    """
    held: list[str] = []
    seen: set[str] = set()
    rows = payload.get(_WITHHELD_SECTION)
    if not isinstance(rows, list):
        return held
    for row in rows:
        if not isinstance(row, dict):
            continue
        identifier = safe_identifier(str(row.get("fqn", "")))
        if identifier and identifier not in seen:
            seen.add(identifier)
            held.append(identifier)
            if len(held) >= MAX_IDENTIFIERS_PER_EVENT:
                break
    return held


#: How a client packs several identifiers into one payload value. The payload is
#: ``dict[str, str]`` on the wire (proto ``map<string, string>``), so a list has to be
#: text — and a comma cannot occur inside an FQN, which is what makes it a separator
#: rather than a guess.
_IDENTIFIER_SEPARATOR = ","


def sanitise_client_payload(
    event_type: str, payload: dict[str, str] | None,
) -> dict[str, str]:
    """Apply the identifier rule (AM-2.2) to a payload a CLIENT posted.

    ## What it does not do

    It judges KEYS, not values. A key nobody declared as holding identifiers is
    forwarded exactly as it arrived — that is deliberate (``file_path`` is a raw
    relative path by decision, AF-115/AF-D1), and it means a future author who adds an
    FQN-bearing key and forgets to declare it leaks. That hole is closed from the other
    side, by the classification gate in ``tests/unit/test_hook_event_contract/``, which
    refuses to build until every payload key of every CLIENT-origin type is either an
    identifier key or a non-identifier with a written reason. A value-shaped sanitiser
    was the alternative and is worse: it would have to guess which strings are FQNs,
    and guessing wrong in the permissive direction is the leak this exists to stop.

    ## What it does

    For each declared identifier key, the comma-joined value is split, each entry is
    put through :func:`safe_identifier` — which drops anything that is not a
    project-scoped FQN, so a branch name or a bare code path is refused rather than
    hashed (ADR-061) — deduplicated, and re-joined.

    Dedup is WITHIN a key and never across keys, because keys may nest: ``addressed``
    is by construction a subset of ``delivered``, so a cross-key dedup would silently
    empty it. The four tiers of a render report do partition, so nothing is lost there
    either way; the nesting case is what decides it.

    A key that arrives empty stays present and empty. Absent and empty are different
    facts to the rollup — "the render named everything" against "this client never
    reported that tier" — and collapsing them would make a complete report
    indistinguishable from a partial one.

    ## The cap, and which way it errs

    One event may not flood a partition, so the identifiers across ALL keys share
    :data:`MAX_IDENTIFIERS_PER_EVENT`, spent in the order the keys are declared —
    ``whole`` before ``not_shown``, so the tier a reader learns most from survives the
    cut. A report truncated here UNDER-counts what the hook rendered, which makes the
    reader's ``hook_count - reported`` residual over-state "no report arrived". Stated
    rather than hidden: it is the same cap every other identifier producer here uses,
    and a delivery wide enough to reach it is already past the point where per-entry
    attribution tells anyone anything.

    Total by construction, like everything else in this module: this runs on the hook's
    critical path and may not raise.
    """
    if not payload:
        return {}

    keys = identifier_keys_for(event_type)
    if not keys:
        return dict(payload)

    out = dict(payload)
    budget = MAX_IDENTIFIERS_PER_EVENT
    for key in keys:
        raw = out.get(key)
        if raw is None:
            continue
        kept: list[str] = []
        seen: set[str] = set()
        for candidate in str(raw).split(_IDENTIFIER_SEPARATOR):
            if len(kept) >= budget:
                break
            safe = safe_identifier(candidate)
            if safe and safe not in seen:
                seen.add(safe)
                kept.append(safe)
        budget -= len(kept)
        out[key] = _IDENTIFIER_SEPARATOR.join(kept)
    return out
