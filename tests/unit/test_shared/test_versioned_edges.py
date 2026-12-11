"""The set of edge kinds that keep a history is checked against the edges that exist.

`VERSIONED_EDGE_KINDS` (ADR-063 point 6) is a product judgement written down as a tuple of
strings, and a tuple of strings is exactly the kind of thing that rots: rename `BELONGS_TO` in
the analysis worker and the constant here keeps naming a relationship nobody writes any more.
Nothing would fail. The reconciler would faithfully version zero edges of that kind, the graph
would hold no history for it, and the only symptom would be an answer that is quietly missing a
dimension — the shape of defect this program keeps finding.

So the truth comes from the OTHER side of the seam: the analysis worker's own inventory of which
layer emits which relationship. That table is maintained because cleanup depends on it, which
makes it a load-bearing fact rather than a second list to remember.
"""

from __future__ import annotations

from ai_council_shared.versioned_edges import (
    VERSIONED_EDGE_KINDS,
    VERSIONED_EDGE_LABEL,
)
from analysis_worker.storage import LAYER_EDGE_SPECS


def _kinds_the_analysis_worker_writes() -> set[str]:
    return {rel for specs in LAYER_EDGE_SPECS.values() for rel, _labels in specs}


class TestTheVersionedSetNamesRealEdges:
    def test_every_versioned_kind_is_an_edge_some_layer_actually_emits(self) -> None:
        written = _kinds_the_analysis_worker_writes()
        unknown = set(VERSIONED_EDGE_KINDS) - written
        assert not unknown, (
            f"{sorted(unknown)} are declared as versioned but no analysis layer writes them. "
            f"Either the relationship was renamed and history for it silently stopped being "
            f"recorded, or the name is a typo. Layers write: {sorted(written)}"
        )

    def test_the_inventory_it_is_checked_against_is_not_empty(self) -> None:
        """Guards the guard: an emptied LAYER_EDGE_SPECS would make the test above vacuous."""
        assert len(_kinds_the_analysis_worker_writes()) > 10

    def test_the_set_is_a_deliberate_subset_not_everything(self) -> None:
        """ADR-063 point 6 forbids versioning everything; this pins that it stayed a choice.

        If someone widens the set to every relationship the worker writes, the growth bound the
        ADR demanded is gone and this says so, rather than the graph doubling quietly.
        """
        assert set(VERSIONED_EDGE_KINDS) < _kinds_the_analysis_worker_writes()

    def test_history_lives_on_its_own_relationship_type(self) -> None:
        """A historical edge must never be matched by a traversal that knows nothing of time.

        ADR-063 point 3: every existing query keeps its meaning only because the versioned layer
        is a type no existing pattern names.
        """
        assert VERSIONED_EDGE_LABEL not in _kinds_the_analysis_worker_writes()
