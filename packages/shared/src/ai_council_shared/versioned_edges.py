"""Which edge kinds keep a history, and why only those (ADR-063 point 6).

ADR-063 accepted temporal edges but left one obligation open in its own text:

    **Growth.** Versioning every edge on every re-analysis is not a property but a
    growth problem ... the ADR must set the boundary (a window of kept history, or
    versioning only the edge types whose history someone needs), not leave it for
    later.

This module is that boundary, in the second of the two forms the ADR named.

## The criterion

A kind earns history when a reader asks *when it changed* — not when it merely exists.
That question is architectural: which components depend on which, which package belongs
to which component, and when a dependency rule was written or broken. Those four kinds
are the L4 architecture layer plus the L2 input it is computed from.

Everything else is deliberately excluded. Nobody asks when a method moved inside its
class, so `HAS_METHOD`, `CONTAINS`, `CALLS`, `IMPORTS` and the rest keep no history —
and they are also where the volume is. Versioning every kind would roughly double the
graph on the first run and grow it again on every analysis after that, which is exactly
what ADR-063 point 6 refuses.

## Why a declared set rather than a rule

There is no property of an edge that says "someone will want this edge's history"; it is
a product judgement, so it is written down as one. Widening it is a one-line edit here
plus a line in the ADR — deliberately cheap, so the answer to "we now need CALLS history"
is a decision, not a refactor.

The set is not trusted on faith: `tests/unit/test_shared/test_versioned_edges.py` checks
every kind against the analysis worker's own `LAYER_EDGE_SPECS`, so a renamed or
misspelled kind fails the build instead of silently versioning nothing.
"""

from __future__ import annotations

VERSIONED_EDGE_KINDS: tuple[str, ...] = (
    # L2 — which package depends on which. "When did A start depending on B?"
    "DEPENDS_ON",
    # L4 — which package sits in which architectural component. "When did this move?"
    "BELONGS_TO",
    # L4 — the dependency rules themselves, and their breaches. "When did this
    # violation appear?" is the single most useful history question the graph can
    # answer, because it dates a regression rather than merely reporting it.
    "ALLOWED_DEPENDENCY",
    "VIOLATES_DEPENDENCY",
)

#: The relationship type the history lives on. It is deliberately ONE type with the
#: semantic kind demoted to a property: a historical edge must never be mistaken for a
#: live one by a traversal that does not know about time (ADR-063 point 3 — every
#: existing query keeps its meaning because it never matches this type).
VERSIONED_EDGE_LABEL = "VERSIONED_EDGE"
