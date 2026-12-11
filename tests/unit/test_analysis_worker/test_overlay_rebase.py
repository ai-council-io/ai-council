"""Moving analysis output into an overlay's namespace (ADR-061 §5, B4.1.b).

The trap this exists to close: nodes are MERGEd on FQN, and an FQN carries the
project id. Persisting a task's working copy under an overlay ``project_id``
while its nodes still carry the BASE prefix does not create an overlay — it
overwrites the project's real nodes with a state that exists only inside one
agent's stand, one MERGE at a time, and nothing reports it.
"""
from __future__ import annotations

from ai_council_plugins.context import EdgeData, NodeData
from analysis_worker.storage import rebase_edge, rebase_fqn, rebase_node

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/task-1"


class TestRebaseFqn:
    def test_it_moves_the_project_prefix(self) -> None:
        assert rebase_fqn(f"{PID}::file/api/x.py", PID, OVERLAY) == (
            f"{OVERLAY}::file/api/x.py"
        )

    def test_the_rest_of_the_fqn_is_untouched(self) -> None:
        """Everything after the prefix identifies the entity and must survive, or
        the overlay stops being comparable with the base."""
        moved = rebase_fqn(f"{PID}::class/api/Service::method", PID, OVERLAY)
        assert moved.endswith("::class/api/Service::method")

    def test_an_fqn_from_elsewhere_is_left_alone(self) -> None:
        """A synthetic id built some other way is not something to guess at."""
        assert rebase_fqn("other::file/x", PID, OVERLAY) == "other::file/x"

    def test_a_bare_fqn_is_left_alone(self) -> None:
        assert rebase_fqn("file/x", PID, OVERLAY) == "file/x"


class TestRebaseNode:
    def test_the_node_moves(self) -> None:
        node = NodeData(
            label="File", fqn=f"{PID}::file/api/x.py", properties={"path": "api/x.py"},
        )
        moved = rebase_node(node, PID, OVERLAY)
        assert moved.fqn == f"{OVERLAY}::file/api/x.py"
        assert moved.label == "File"

    def test_an_fqn_repeated_in_properties_moves_with_it(self) -> None:
        """Several layers write the FQN into properties as well. Left behind it
        points at the base node, and a reader following it leaves the overlay
        without noticing."""
        node = NodeData(
            label="File",
            fqn=f"{PID}::file/api/x.py",
            properties={"fqn": f"{PID}::file/api/x.py"},
        )
        moved = rebase_node(node, PID, OVERLAY)
        assert moved.properties["fqn"] == f"{OVERLAY}::file/api/x.py"

    def test_the_original_is_not_mutated(self) -> None:
        """The same results are also formalised into the report, which is diffed
        against main by FQN. Mutating in place would make every smell read as
        newly introduced."""
        node = NodeData(label="File", fqn=f"{PID}::file/api/x.py", properties={})
        rebase_node(node, PID, OVERLAY)
        assert node.fqn == f"{PID}::file/api/x.py"


class TestRebaseEdge:
    def test_both_ends_move(self) -> None:
        """One end left behind would wire the overlay into the base graph — the
        exact leak the overlay exists to prevent."""
        edge = EdgeData(
            source_fqn=f"{PID}::file/api/x.py",
            target_fqn=f"{PID}::file/api/y.py",
            edge_type="IMPORTS",
        )
        moved = rebase_edge(edge, PID, OVERLAY)
        assert moved.source_fqn == f"{OVERLAY}::file/api/x.py"
        assert moved.target_fqn == f"{OVERLAY}::file/api/y.py"
        assert moved.edge_type == "IMPORTS"
