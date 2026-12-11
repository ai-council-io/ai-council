"""Every spelling of an identifier the product derives from it, for a rewrite that has to reach them all.

What it does not know: a spelling nobody wrote here. A derivation added later — an id without its dashes,
an id cut where a text reaches its length cap — keeps the old id through every rewrite built on this list,
and a comparison that uses the same list on both sides calls the result equal. That is why an exact copy
is also searched for TRACES (the start of each source id, in any value, whatever replaced what): that
check shares nothing with this list and finds the spelling it lacks. Search tokens cut from an id
(``ba39 dd43 …``) are not a spelling either: vector-service derives them again on every write.

The case that made it (the first exact copy of `keycloak-bench`, 2026-10-28): the TypeScript package of
the clone root `/clones/<project id>/` is named `ts_package/<project id with "_" for "-">` — in its fqn,
its `qualified_name` and the L1 layer metadata. The copy replaced the id as written, kept the source's id
in those three values, and both its graph digest and its point-by-point check called it exact, because
they replaced the same single spelling.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Final

#: How the product spells an identifier: as written, and with "_" for "-" where it names something after
#: a directory that carries the id.
SPELLINGS: Final[tuple[Callable[[str], str], ...]] = (
    lambda identifier: identifier,
    lambda identifier: identifier.replace("-", "_"),
)


def spelled_pairs(pairs: Iterable[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Each ``(old, new)`` pair once per spelling, in order, without repeating a pair a spelling leaves as
    it was (an id with no dash, a placeholder)."""
    spelled: list[tuple[str, str]] = []
    for old, new in pairs:
        for spell in SPELLINGS:
            pair = (spell(old), spell(new))
            if pair not in spelled:
                spelled.append(pair)
    return tuple(spelled)
