"""An overlay holds the DIFFERENCE, not a copy (ADR-061 §5, B4.1.c).

A copy of 46k nodes per branch is not a design anyone can run, so the overlay
keeps the changed files' nodes — plus whatever is needed for their edges to
survive the writer's MATCH-both-ends.
"""
from __future__ import annotations

from ai_council_plugins.context import EdgeData, NodeData
from analysis_worker.storage import OVERLAY_STUB_PROPERTY, overlay_difference

PID = "p1"


def node(path: str, *, label: str = "File") -> NodeData:
    return NodeData(
        fqn=f"{PID}::file/{path}", label=label, properties={"path": path},
    )


def edge(src: str, dst: str) -> EdgeData:
    return EdgeData(
        source_fqn=f"{PID}::file/{src}",
        target_fqn=f"{PID}::file/{dst}",
        edge_type="IMPORTS",
    )


class TestWhatIsKept:
    def test_only_changed_files_become_overlay_nodes(self) -> None:
        nodes = [node("api/x.py"), node("api/y.py"), node("web/z.py")]

        kept, _edges = overlay_difference(nodes, [], {"api/x.py"})

        assert [n.fqn for n in kept] == [f"{PID}::file/api/x.py"]

    def test_an_edge_out_of_changed_work_survives(self) -> None:
        """An import ADDED by the work is a difference even when the thing
        imported did not change."""
        nodes = [node("api/x.py"), node("lib/util.py")]

        kept, edges = overlay_difference(
            nodes, [edge("api/x.py", "lib/util.py")], {"api/x.py"},
        )

        assert len(edges) == 1
        assert {n.fqn for n in kept} == {
            f"{PID}::file/api/x.py", f"{PID}::file/lib/util.py",
        }

    def test_the_unchanged_end_is_kept_as_a_stub(self) -> None:
        """Not as a full node: the base already has the real one, and a layered
        read must prefer it over this husk (B4.3)."""
        nodes = [node("api/x.py"), node("lib/util.py")]

        kept, _edges = overlay_difference(
            nodes, [edge("api/x.py", "lib/util.py")], {"api/x.py"},
        )

        stub = next(n for n in kept if n.fqn.endswith("lib/util.py"))
        assert stub.properties.get(OVERLAY_STUB_PROPERTY) == "true"
        assert stub.label == "File"
        assert "path" not in stub.properties

    def test_an_edge_into_changed_work_survives_too(self) -> None:
        nodes = [node("api/x.py"), node("lib/util.py")]

        _kept, edges = overlay_difference(
            nodes, [edge("lib/util.py", "api/x.py")], {"api/x.py"},
        )

        assert len(edges) == 1

    def test_an_edge_touching_nothing_changed_is_dropped(self) -> None:
        nodes = [node("api/x.py"), node("lib/a.py"), node("lib/b.py")]

        _kept, edges = overlay_difference(
            nodes, [edge("lib/a.py", "lib/b.py")], {"api/x.py"},
        )

        assert edges == []


class TestTheEdgesAlwaysLand:
    def test_an_edge_whose_far_end_cannot_be_stubbed_is_dropped(self) -> None:
        """The analysis produced no node for that end, so nothing can stand in
        for it. Inventing a label would put a fictional node in the graph, and
        keeping the edge would have the writer drop it silently — the counts the
        caller logs would then be a lie."""
        nodes = [node("api/x.py")]

        kept, edges = overlay_difference(
            nodes, [edge("api/x.py", "ghost.py")], {"api/x.py"},
        )

        assert edges == []
        assert [n.fqn for n in kept] == [f"{PID}::file/api/x.py"]

    def test_every_kept_edge_has_both_ends_present(self) -> None:
        """The invariant the whole stub mechanism exists for."""
        nodes = [node("api/x.py"), node("lib/a.py"), node("lib/b.py")]
        edges_in = [
            edge("api/x.py", "lib/a.py"),
            edge("lib/b.py", "api/x.py"),
            edge("lib/a.py", "lib/b.py"),
        ]

        kept, edges = overlay_difference(nodes, edges_in, {"api/x.py"})

        present = {n.fqn for n in kept}
        assert all(
            e.source_fqn in present and e.target_fqn in present for e in edges
        )


class TestAnEmptyDiff:
    def test_no_changed_files_means_no_overlay(self) -> None:
        """"Nothing changed" is a real answer. Writing the whole tree because the
        diff came back empty is how a guard becomes the failure it guards
        against."""
        nodes = [node("api/x.py"), node("lib/a.py")]

        kept, edges = overlay_difference(
            nodes, [edge("api/x.py", "lib/a.py")], set(),
        )

        assert (kept, edges) == ([], [])
