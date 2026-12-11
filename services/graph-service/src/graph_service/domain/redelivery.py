"""Withholding knowledge the reader already holds (AM-2.3.d, ADR-157, KC-0.1).

The Read hook asks `context-for-path` on every file of every turn, and a session working one
directory keeps asking about that directory for hours. Measured 2026-08-27 in a single session:
nine entries anchored on `docs/` arrived six or seven times and `scripts/typecheck.sh`'s ten
arrived four, at 40-60 KB a delivery.

## What this module does NOT do — first

* **It never decides what the reader holds.** The request says so (`held`): the entries the
  hook showed the reader WHOLE in its current window of context, each keyed by the version shown
  and aged in minutes by the reader's own clock. Until KC-0.1 this module asked telemetry what
  the session had been handed, and the answer was what the server RETURNED — measured over seven
  days, 3 193 of 24 478 returned entries (13 %) had been shown whole; the rest were quoted, named
  or cut by the channel's budget, and were then withheld on the next file under "delivered to
  this session earlier". Whether an entry reached the reader is known only to the hook that put
  it there, so the hook says it (convention `a-delivery-verdict-is-produced-by-the-doer`).
* **It never touches conventions.** Only knowledge entries are withheld. A rule the reader has
  already seen is still the rule, and this project forbids delivering one in anything but whole
  form.
* **It never suppresses on absent evidence.** No `held`, a zero window, a malformed key, an entry
  without an fqn, an entry without a `content_hash` — each withholds nothing. A dedup that fails
  closed silences the channel and is indistinguishable from one that works. The last one is not
  pedantry: a key over the empty version equals itself forever, so a row whose query forgot the
  version would be matched against a key the reader recorded for ANY version of it — the edit
  since would never arrive. Found 2026-09-30: the queries projected the version and the shaper
  dropped it, and both ends keyed every entry over the empty version.
* **It asks no other service.** The telemetry read it replaced sat on the Read hook's critical
  path with a 1.5-second deadline and, under an analysis's load, missed it and delivered
  everything again (`knowledge/note/2ca89877bc8746ffbc4b5d5a60d49023`).

## Why the decision still lives here

graph-service PRODUCES the payload, so it withholds from it: the delivery record the gateway
writes is built from what this service returned, and with the filter upstream the record and the
response describe the same thing by construction.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Iterable
from typing import Any, Protocol

from ai_council_shared.knowledge_redelivery import HELD_MAX_ITEMS, delivery_key

__all__ = ["held_within", "without_held"]

#: What `delivery_key` makes. Anything else cannot match an entry and is read as nothing.
_KEY = re.compile(r"[0-9a-f]{16}")


class _Held(Protocol):
    """One `HeldKnowledge` off the wire — typed by what is read, so tests can hand dataclasses."""

    key: str
    age_minutes: int


def held_within(held: Iterable[_Held], window_minutes: int) -> frozenset[str]:
    """The keys the reader holds that were shown less than ``window_minutes`` ago.

    Pure and total. A zero window holds nothing — the reader's own choice of a body on every
    touch. Only the first `HELD_MAX_ITEMS` items are read: the hook sends the newest first, so
    the cap drops the oldest, and a dropped entry arrives again rather than going missing. A key
    that is not sixteen lowercase hex characters is dropped rather than read loosely.
    """
    if window_minutes <= 0:
        return frozenset()
    keys: set[str] = set()
    for item in itertools.islice(held, HELD_MAX_ITEMS):
        key = str(item.key)
        if _KEY.fullmatch(key) and 0 <= int(item.age_minutes) < window_minutes:
            keys.add(key)
    return frozenset(keys)


#: What a withheld entry is reduced to. Exactly the three fields a reader needs to reach it
#: again — ``fqn`` is the argument :func:`get_knowledge` takes, ``title`` and ``type`` are what
#: make a line worth reading before spending a call on it.
#:
#: Deliberately NOT the whole row. Withholding exists to stop re-spending the channel on bodies
#: the reader already has; a withheld row carrying `content` would re-deliver precisely what was
#: withheld, under a sentence saying it had not been.
_ADDRESS_FIELDS = ("fqn", "title", "type")


def without_held(
    entries: list[dict[str, Any]],
    held: Collection[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop the entries the reader holds in the version it holds; return the rest and their ADDRESSES.

    Pure and total. ``held`` empty returns the input unchanged, and the input list is never
    mutated. An entry is matched by `delivery_key(fqn, content_hash)`, so one edited since it was
    shown is delivered — the reader holds the old text.

    ## Why the second half is rows and not a count

    It used to be an ``int``, and the only thing downstream could say was "N of them were
    delivered earlier" — true, and useless the moment those entries are no longer in the
    reader's context. A knowledge FQN is the address `get_knowledge` takes, so the name is the
    road back, and printing it is the whole repair. (The neighbouring convention about rules
    points the other way — a rule's name is not an address — and must not be carried over by
    analogy.)
    """
    if not entries or not held:
        return entries, []

    kept: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    for entry in entries:
        fqn = str(entry.get("fqn") or "")
        version = str(entry.get("content_hash") or "")
        # No version, no match: see "It never suppresses on absent evidence" above.
        if fqn and version and delivery_key(fqn, version) in held:
            withheld.append({f: str(entry.get(f) or "") for f in _ADDRESS_FIELDS})
            continue
        kept.append(entry)
    if not withheld:
        return entries, []
    return kept, withheld
