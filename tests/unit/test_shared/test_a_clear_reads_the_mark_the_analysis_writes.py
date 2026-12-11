"""The mark a project clear reads is the one the analysis writer stamps (ADR-180).

"Clear analysis data" promised to keep the knowledge base and deleted every node carrying the
project's id: on ai_council that was 2 601 knowledge entries, 92 conventions, 221 verdicts and
3 options (counted 2026-09-28, nothing deleted). A clear now takes only nodes the analysis
stamped as its own. The mark is shared for the reason `OVERLAY_AUTHORED` is: one side writes
it (analysis-worker's `node_row`) and another reads it (the purge query), and a second
spelling would not fail — it would make the clear quietly take nothing, or everything.
"""

from __future__ import annotations

from ai_council_shared.graph_labels import GOVERNED_LABELS
from ai_council_shared.graph_origin import (
    ANALYSIS_ORIGIN,
    ORIGIN_PROPERTY,
    analysis_origin_predicate,
    authored_predicate,
)
from ai_council_shared.overlays import OVERLAY_AUTHORED


def test_the_predicate_reads_the_property_the_writer_sets() -> None:
    predicate = analysis_origin_predicate("n")
    assert f"n.{ORIGIN_PROPERTY}" in predicate
    assert f"'{ANALYSIS_ORIGIN}'" in predicate


def test_an_unmarked_node_is_not_the_analysis_s() -> None:
    # The safe direction: a node nobody marked — authored, written before ADR-180, or by a
    # writer that forgot — must read as NOT analysis output, so a clear keeps it.
    assert "coalesce(" in analysis_origin_predicate("n")


def test_the_variable_is_the_callers() -> None:
    assert analysis_origin_predicate("x").startswith("coalesce(x.")


class TestAuthored:
    """What a purge report counts as someone's work, from the definitions already kept."""

    def test_every_governed_label_is_authored(self) -> None:
        predicate = authored_predicate("n")
        for label in GOVERNED_LABELS:
            assert f"n:{label}" in predicate

    def test_a_review_s_overlay_node_is_authored(self) -> None:
        assert f"n.{OVERLAY_AUTHORED}" in authored_predicate("n")

    def test_the_disjunction_is_parenthesised(self) -> None:
        # Joined into a larger WHERE with AND, an unparenthesised OR would take the whole
        # predicate with it.
        predicate = authored_predicate("n")
        assert predicate.startswith("(") and predicate.endswith(")")
