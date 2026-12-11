"""Why a convention is inactive — one definition, for everyone who asks.

A `:Convention` can be inactive for three different reasons, and the whole point
of keeping them apart is that they call for different treatment:

* **deleted by an operator** — `deleted_at` + `deleted_by` stamped and `enabled`
  false. A deliberate human removal. Restorable, and a policy re-sync must never
  undo it.
* **retired by policy** — `retired_by` (plus `superseded_by_fqn`) set. Superseded
  by a newer default, but still explanatory: it belongs in the book.
* **simply switched off** — `enabled` false and nothing else. A temporary state
  an operator toggles.

Collapsing the three into one flag is a mistake this project has already paid
for: a policy re-sync revived a rule a human had deliberately removed. The
comment on ``SOFT_DELETE_CONVENTION_CYPHER`` records that lesson, and the
canonical export repeated it in another place — it projected `enabled` alone, so
a deleted rule arrived in the target project as merely disabled (AF-28).

The predicate lives here, in ``shared``, because three surfaces need the same
answer and only two of them can see graph-service's domain package: the domain
itself, the bundle export policy that runs inside rag-service, and the UI
(``ui/src/features/conventions/lib/filter-conventions.ts``, which is a TypeScript
mirror and has to agree — the count and the list are on the same screen).
"""

from __future__ import annotations

from typing import Any


def is_operator_deleted(entry: dict[str, Any]) -> bool:
    """True only while an operator's deletion is in effect.

    Two traps live in this one predicate, and both have already been paid for
    once. ``deleted_at`` is kept as history after a restore, so the stamp alone
    is not the state — ``enabled`` has to be false as well. And retirement can
    land on a rule that already carries a stamp, while a retired rule still
    belongs in the book: superseded, but explanatory.

    Accepts either shape the two callers hold: the domain's decoded summary
    (``enabled`` as a real bool, deletion keys absent when unset) and the raw
    Neo4j property view (``"true"`` / ``"false"`` strings). ``_truthy`` is what
    reconciles them, and it is the reason a caller never has to normalise first.
    """
    return (
        _truthy(entry.get("deleted_at"))
        and not _truthy(entry.get("enabled"))
        and not _truthy(entry.get("retired_by"))
    )


def _truthy(value: object) -> bool:
    """Neo4j-shaped truth: the string ``"false"`` is false, not a non-empty str.

    Booleans pass through. Anything else is judged by emptiness, so an absent
    property, ``""`` and ``None`` all read as "not set".
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return bool(value) and value != "false"
    return bool(value)


__all__ = ["is_operator_deleted"]
