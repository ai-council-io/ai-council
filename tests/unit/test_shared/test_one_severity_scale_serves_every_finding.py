"""Analyzer findings and review findings share one severity vocabulary.

They land in the same unified feed, so a second scale would make the feed
unsortable across its two halves — and two vocabularies for one idea drift
invisibly, because each looks right on its own.

The scale was live before review existed. Measured on this deployment's Neo4j,
2026-09-01::

    medium 28046 · high 2501 · low 2345 · info 267 · critical 21

So the question was never "what scale should review use" but "where does the one
scale live". It lives in `ai_council_shared.severity`; `providers.types`
re-exports it, so every existing importer keeps its import.
"""

from __future__ import annotations

from ai_council_plugins.providers.types import Severity as PluginSeverity
from ai_council_shared.severity import Severity, worst_first


def test_the_plugin_scale_is_the_shared_one() -> None:
    """Identity, not equality. Two enums with the same five members compare
    unequal member-by-member and would pass any value-based check while being
    two vocabularies — which is the thing this module exists to prevent."""
    assert PluginSeverity is Severity


def test_the_scale_is_the_one_the_graph_already_holds() -> None:
    assert {s.value for s in Severity} == {"critical", "high", "medium", "low", "info"}


def test_worst_first_is_derived_from_the_declaration_not_restated() -> None:
    """The order is the declaration order, read off the enum.

    A second list beside the enum is the hand-maintained registry the project
    forbids: adding a member would leave it unranked, and an unranked member
    sorts arbitrarily rather than failing.
    """
    assert list(worst_first(list(Severity))) == list(Severity)
    assert [s.value for s in worst_first([Severity.LOW, Severity.CRITICAL])] == [
        "critical", "low"]


def test_every_member_has_a_rank() -> None:
    """The positive control: a ranking covering four of five would sort the fifth
    arbitrarily and look correct on every example above."""
    assert sorted(worst_first.rank(s) for s in Severity) == list(range(len(Severity)))


def test_sorting_is_stable_within_one_severity() -> None:
    """Two findings of equal severity keep the order they arrived in — otherwise
    one diff produces two different top-three lists on two runs."""
    pairs = [(Severity.HIGH, "a"), (Severity.HIGH, "b"), (Severity.CRITICAL, "c")]
    assert [tag for _, tag in sorted(pairs, key=lambda p: worst_first.rank(p[0]))] == [
        "c", "a", "b"]
