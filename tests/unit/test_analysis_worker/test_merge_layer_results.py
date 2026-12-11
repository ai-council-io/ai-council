"""Folding per-layer analysis output into one graph (ADR-061 B4.4).

``run_analysis_collected`` returns one ``AnalysisResult`` PER LAYER, while an overlay
is written in one piece. Storing layer by layer instead would let an early
layer's sketch of a node — or worse, a stub kept only so an edge has an end
(B4.1.c) — be written after the real node and win by arriving last.

Later layers win here PER PROPERTY, for the same reason they win in the ordinary
persist path: `SET n += $properties` merges, so a later layer enriches what an
earlier one outlined instead of erasing it.

That parity was CLAIMED before it was true. The fold replaced the whole node, so
a later layer holding three keys deleted the eight an earlier layer had written
— measured on the live graph 2026-09-01, and the tests below could not see it
because every one of them gave the earlier layer nothing worth keeping::

    File      extension 1.000 -> 0.179   name 1.000 -> 0.179   loc 0.882 -> 0.177
    Endpoint  path / path_pattern / http_method    0.646 -> 0.313
    PHPFile   is_test   2069 nodes -> 0

(share of nodes carrying the key, base against overlay, stubs excluded — a rate
rather than a count, because the two sides are different files.)
"""
from __future__ import annotations

from pathlib import Path

import ai_council_plugins
from ai_council_plugins.context import (
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from analysis_worker import storage
from analysis_worker.storage import (
    OVERLAY_STUB_PROPERTY,
    merge_layer_results,
)


def _result(nodes: list[NodeData], edges: list[EdgeData]) -> AnalysisResult:
    return AnalysisResult(
        layer="L1", language=Language.PYTHON, nodes=nodes, edges=edges,
    )


def node(fqn: str, **props: str) -> NodeData:
    return NodeData(fqn=fqn, label="File", properties=dict(props))


def edge(src: str, dst: str, kind: str = "IMPORTS") -> EdgeData:
    return EdgeData(source_fqn=src, target_fqn=dst, edge_type=kind)


class TestNodes:
    def test_every_layer_contributes(self) -> None:
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a")], []),
            "L5": _result([node("b")], []),
        })

        assert [n.fqn for n in nodes] == ["a", "b"]

    def test_a_node_seen_twice_appears_once(self) -> None:
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a")], []),
            "L5": _result([node("a")], []),
        })

        assert len(nodes) == 1

    def test_the_later_layer_wins(self) -> None:
        """L1 outlines a node, L5 fills it in. Keeping L1's version would store
        the sketch and drop everything the later layers worked out.

        NOT discriminating on its own, and that is why the defect below lived
        here for months: L1 contributes nothing, so replacing and merging give
        the same answer. :class:`TestALaterLayerEnrichesRatherThanReplaces` is
        the half this one cannot see.
        """
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a")], []),
            "L5": _result([node("a", arch_group="api")], []),
        })

        assert nodes[0].properties.get("arch_group") == "api"

    def test_a_real_node_beats_a_stub_regardless_of_layer_order(self) -> None:
        """The one case where "later wins" would be wrong. A stub exists solely
        so an edge has an end; letting it overwrite the real node would replace a
        described file with a husk, and the layered read (B4.3) would then prefer
        that husk over the base's full node."""
        real = node("a", path="api/x.py")
        stub = NodeData(
            fqn="a", label="File", properties={OVERLAY_STUB_PROPERTY: "true"},
        )
        nodes, _edges = merge_layer_results({
            "L1": _result([real], []),
            "L5": _result([stub], []),
        })

        assert nodes[0].properties.get("path") == "api/x.py"
        assert OVERLAY_STUB_PROPERTY not in nodes[0].properties

    def test_a_stub_is_kept_when_nothing_better_exists(self) -> None:
        stub = NodeData(
            fqn="a", label="File", properties={OVERLAY_STUB_PROPERTY: "true"},
        )
        nodes, _edges = merge_layer_results({"L1": _result([stub], [])})

        assert len(nodes) == 1

    def test_the_order_of_first_appearance_is_kept(self) -> None:
        """Writes go out in batches and the graph writer MATCHes both ends of an
        edge; a stable order keeps a rerun's batches identical."""
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a"), node("b")], []),
            "L5": _result([node("b", x="1"), node("c")], []),
        })

        assert [n.fqn for n in nodes] == ["a", "b", "c"]


class TestALaterLayerEnrichesRatherThanReplaces:
    """Parity with `SET n += $properties`, which is what the docstring promised.

    Every test here supplies the earlier layer with something the later one does
    NOT mention. That is the only input on which replacing and merging differ —
    and it is exactly the input the suite never had.
    """

    def test_a_property_only_the_earlier_layer_knew_survives(self) -> None:
        """The discriminating input, in the shape the live graph showed.

        L1 inventories the file (`extension`, `language`, `name`); a later layer
        adds `effective_loc` and mentions nothing else. Under replacement the
        node keeps ONE key and the first three are gone — 82% of overlay File
        nodes on the stand.
        """
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a", extension="py", language="python",
                                name="x.py")], []),
            "L9": _result([node("a", effective_loc="40")], []),
        })

        assert nodes[0].properties == {
            "extension": "py", "language": "python", "name": "x.py",
            "effective_loc": "40",
        }

    def test_where_both_layers_speak_the_later_one_is_believed(self) -> None:
        """The positive control for the merge.

        An implementation that merged the other way round — earlier wins — would
        satisfy the test above and reintroduce the sketch-beats-analysis defect
        the fold exists to prevent.
        """
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a", loc="10", name="x.py")], []),
            "L9": _result([node("a", loc="40")], []),
        })

        assert nodes[0].properties == {"loc": "40", "name": "x.py"}

    def test_three_layers_accumulate(self) -> None:
        """Folding is not pairwise-only: a middle layer must not reset the
        accumulation for the one after it."""
        nodes, _edges = merge_layer_results({
            "L1": _result([node("a", extension="py")], []),
            "L5": _result([node("a", arch_group="api")], []),
            "L9": _result([node("a", effective_loc="40")], []),
        })

        assert set(nodes[0].properties) == {
            "extension", "arch_group", "effective_loc"}

    def test_the_earlier_layer_s_dict_is_not_mutated(self) -> None:
        """The fold reads plugin output that the caller still holds. Merging in
        place would edit an earlier layer's own result, and the layer that wrote
        it would then describe something it never produced."""
        first = node("a", extension="py")
        merge_layer_results({
            "L1": _result([first], []),
            "L9": _result([node("a", effective_loc="40")], []),
        })

        assert first.properties == {"extension": "py"}


class TestTheStubMarkNeverReachesARealNode:
    """Why the fold cannot simply merge everything.

    A stub is a husk carrying one property, and `overlay_stub` decides whether a
    layered read (B4.3) prefers the base node's full properties over this one.
    Merged into a real node it would make a described file read as a husk — the
    exact inversion the stub rule exists to prevent — so the merge branch is
    reachable only when NEITHER side is a stub, and a stub is never a source of
    properties for anything.
    """

    def test_a_stub_arriving_first_is_replaced_whole_not_merged(self) -> None:
        """The discriminating input for the design, and the one a naive
        property-union gets wrong: merging would carry `overlay_stub` forward
        into the real node's properties and no test above would notice."""
        stub = NodeData(
            fqn="a", label="File", properties={OVERLAY_STUB_PROPERTY: "true"},
        )
        nodes, _edges = merge_layer_results({
            "L1": _result([stub], []),
            "L9": _result([node("a", extension="py")], []),
        })

        assert nodes[0].properties == {"extension": "py"}

    def test_a_stub_arriving_later_adds_nothing_at_all(self) -> None:
        real = node("a", extension="py", name="x.py")
        stub = NodeData(
            fqn="a", label="File", properties={OVERLAY_STUB_PROPERTY: "true"},
        )
        nodes, _edges = merge_layer_results({
            "L1": _result([real], []),
            "L9": _result([stub], []),
        })

        assert nodes[0].properties == {"extension": "py", "name": "x.py"}

    def test_a_stub_over_a_stub_stays_a_stub(self) -> None:
        """Nothing described this node, so the husk is the honest answer — and
        the edge that needed an end still has one."""
        def stub() -> NodeData:
            return NodeData(fqn="a", label="File",
                            properties={OVERLAY_STUB_PROPERTY: "true"})

        nodes, _edges = merge_layer_results({
            "L1": _result([stub()], []), "L9": _result([stub()], []),
        })

        assert nodes[0].properties == {OVERLAY_STUB_PROPERTY: "true"}

    def test_no_layer_in_this_repository_actually_emits_a_stub(self) -> None:
        """The declared blind spot, pinned rather than left to be rediscovered.

        Measured 2026-09-01: `overlay_stub` is written in exactly one place,
        `overlay_difference`, which runs AFTER this fold. So the guard above is
        defensive — it cannot fire on today's inputs, and the tests that drive it
        build the stub by hand.

        Kept and pinned anyway: the fold is what makes arrival order not matter,
        and a future layer emitting a placeholder is precisely the case it was
        written for. What must not happen is someone reading the guard as
        evidence that stubs reach it today.
        """
        plugins = Path(ai_council_plugins.__file__).parent
        emitters = [
            path.relative_to(plugins).as_posix()
            for path in plugins.rglob("*.py")
            if OVERLAY_STUB_PROPERTY in path.read_text(encoding="utf-8")
        ]

        assert emitters == [], (
            "a layer now emits an overlay stub, so the guard in "
            "merge_layer_results is live and this docstring is stale: "
            f"{emitters}"
        )
        # The control: the sweep can find the property where it IS written.
        assert OVERLAY_STUB_PROPERTY in Path(storage.__file__).read_text(
            encoding="utf-8",
        ), "the sweep found nothing anywhere — it is broken, not the tree clean"


class TestEdges:
    def test_the_same_edge_from_two_layers_appears_once(self) -> None:
        nodes_edges = merge_layer_results({
            "L1": _result([], [edge("a", "b")]),
            "L5": _result([], [edge("a", "b")]),
        })

        assert len(nodes_edges[1]) == 1

    def test_two_kinds_between_the_same_pair_both_survive(self) -> None:
        """Type is part of an edge's identity — collapsing on the pair alone
        would silently drop one of two real relationships."""
        _nodes, edges = merge_layer_results({
            "L1": _result([], [edge("a", "b", "IMPORTS")]),
            "L5": _result([], [edge("a", "b", "DEPENDS_ON")]),
        })

        assert len(edges) == 2

    def test_direction_is_part_of_identity(self) -> None:
        _nodes, edges = merge_layer_results({
            "L1": _result([], [edge("a", "b")]),
            "L5": _result([], [edge("b", "a")]),
        })

        assert len(edges) == 2


class TestNothing:
    def test_no_layers_is_not_an_error(self) -> None:
        assert merge_layer_results({}) == ([], [])

    def test_a_layer_that_produced_nothing_is_skipped(self) -> None:
        nodes, edges = merge_layer_results({
            "L1": _result([], []),
            "L5": _result([node("a")], []),
        })

        assert ([n.fqn for n in nodes], edges) == (["a"], [])
