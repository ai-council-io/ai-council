"""An overlay holds two kinds of node, and the overlay prune may only take one.

`prune_overlay`'s passes say out loud what they are for: nodes of files that no longer
differ from the base, and nodes that had "no standing of their own" — a stub kept solely
to give an edge an end, a package node there because its modules were. All of them are
DERIVED: they exist because a file in the diff did, and when that file goes they
describe nothing.

A review verdict or finding is not derived. Somebody wrote it ABOUT the branch's change,
as its author measured that change, and whether it still stands is the author's to say
(ADR-171). Neither edge-lessness nor the overlay's own difference from the base answers
that, so the authored node carries a mark and both passes read it.

The mark lives in `ai_council_shared.overlays` for the reason that module exists:
**review-service writes it and graph-service reads it**, and a second spelling of
`'true'` on either side would make the sweep silently take the findings — the
exact failure the module's docstring describes for the overlay id itself.
"""

from __future__ import annotations

from ai_council_shared.overlays import (
    OVERLAY_AUTHORED,
    authored_overlay_predicate,
    authored_overlay_props,
)
from graph_service.domain.overlay_prune import (
    PRUNE_OVERLAY_BY_PATH,
    PRUNE_OVERLAY_ORPHANS,
)


def test_the_writer_and_the_sweep_read_one_spelling() -> None:
    """The discriminating input for the drift this module exists to prevent.

    Two literals that happen to agree today pass every other test in this file.
    This one fails when they stop agreeing, because both come from one source.
    """
    key, value = next(iter(authored_overlay_props().items()))
    assert key == OVERLAY_AUTHORED
    predicate = authored_overlay_predicate("n")
    assert f"n.{key}" in predicate
    assert f"'{value}'" in predicate


def test_the_orphan_sweep_carries_the_predicate_verbatim() -> None:
    """Asserted against the QUERY, not against a fake.

    A fake pruner returns whatever the test puts in it, so it cannot show that
    the shipped Cypher exempts anything. The query is what Neo4j will run.
    """
    assert authored_overlay_predicate("n") in PRUNE_OVERLAY_ORPHANS


def test_the_path_sweep_carries_it_too() -> None:
    """Neither pass takes an authored node (ADR-171).

    The path pass asks whether a file still differs from the base's TIP — the overlay's
    measure, right for the code nodes derived from that difference. An authored node is
    about the branch's change as its AUTHOR measured it, and since ADR-169 review measures
    a branch from where it left its base: on a merged branch every reviewed file matches
    the base's tip and is still the change the review judged. The pass took every verdict
    and finding of such a line (PROJ-10387, 2026-09-27: `pruned: 25 by path`), and the state
    it left read "covered" over nothing. A review finding keeps its place ON the node
    (`file_path`), so there is no separate place for the pass to take instead.
    """
    assert authored_overlay_predicate("n") in PRUNE_OVERLAY_BY_PATH


def test_the_mark_is_a_string_because_the_graph_stores_strings() -> None:
    """Overlay node properties are written as strings (`overlay_stub = 'true'`),
    and a boolean here would compare false against every row."""
    assert all(isinstance(v, str) for v in authored_overlay_props().values())
