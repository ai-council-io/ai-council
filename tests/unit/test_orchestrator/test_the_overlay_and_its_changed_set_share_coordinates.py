"""The overlay's nodes and its changed-path list must be in ONE coordinate system.

D2. The base graph is analysed from the project root, where each repository is a
subdirectory, so a base file is ``app/src/x.py``. A branch overlay was analysed
from the exported REPOSITORY tree, so the same file was ``src/x.py`` — one
segment short, and the layered read strips only the SCOPE prefix, so the two
never matched.

The fix moves the export under the repository's name, which moves the overlay's
NODES. `keep` and `rescan` come from ``changed_paths`` inside the repository and
are still repository-relative, so they must move with them.

**Getting that half wrong is the silent one**, and it is why this file exists
rather than testing the prefixing alone: `overlay_difference` keeps a node only
when its path is IN the changed set, so nodes-with-segment against
changed-without yields an EMPTY overlay — which every reader downstream reads as
"this branch changed nothing", not as a broken computation.
"""

from __future__ import annotations

from ai_council_plugins.context import EdgeData, NodeData
from analysis_worker.storage import overlay_difference
from orchestrator_service.coordinates import project_relative

REPO = "app"


def _file_node(path: str) -> NodeData:
    return NodeData(
        fqn=f"pid::file/{path}",
        label="File",
        properties={"path": path, "project_id": "pid"},
    )


# --- the prefixing rule -------------------------------------------------------


def test_every_path_gains_the_repository_segment() -> None:
    assert project_relative(["src/x.py", "README.md"], REPO) == [
        "app/src/x.py", "app/README.md",
    ]


def test_a_repository_with_no_name_changes_nothing() -> None:
    """The control, and not a formality.

    An empty name is the pre-ADR-046 layout where the repository IS the project
    root, so the base carries no segment either. Prefixing there would create
    the same mismatch pointing the other way.
    """
    assert project_relative(["src/x.py"], "") == ["src/x.py"]


def test_an_empty_list_stays_empty() -> None:
    """"The branch no longer differs from its base" is a real answer, and it
    must not become "one path named the repository"."""
    assert project_relative([], REPO) == []


# --- the seam where disagreement is silent ------------------------------------


class TestTheOverlayIsEmptyWhenTheTwoDisagree:
    """Both directions, because one alone is satisfiable by prefixing nothing."""

    def test_agreeing_coordinates_keep_the_node(self) -> None:
        """The control the whole file rests on: a NON-EMPTY overlay.

        Without it, "nothing was left behind" cannot be told apart from "there
        was nothing to leave" — and every assertion about emptiness below would
        be satisfied by a version that keeps nothing, ever.
        """
        nodes = [_file_node("app/src/x.py")]

        kept, _ = overlay_difference(nodes, [], project_relative(["src/x.py"], REPO))

        assert [n.fqn for n in kept] == ["pid::file/app/src/x.py"]

    def test_nodes_with_the_segment_and_a_changed_set_without_it_keep_nothing(
        self,
    ) -> None:
        """The defect this change must not introduce.

        This is what shipping the export move WITHOUT the prefixing produces —
        and the resulting empty overlay is indistinguishable, downstream, from a
        branch that genuinely changed nothing.
        """
        nodes = [_file_node("app/src/x.py")]

        kept, _ = overlay_difference(nodes, [], ["src/x.py"])

        assert kept == [], "the fixture no longer reproduces the mismatch"

    def test_nodes_without_the_segment_and_a_changed_set_with_it_keep_nothing(
        self,
    ) -> None:
        """The reverse — the double-prefix trap.

        A multi-repo task stand already ships paths carrying the segment; adding
        it again would put the changed set one segment AHEAD of the nodes. Same
        empty overlay, opposite cause.
        """
        nodes = [_file_node("src/x.py")]

        kept, _ = overlay_difference(nodes, [], project_relative(["src/x.py"], REPO))

        assert kept == []

    def test_a_legacy_layout_agrees_with_itself(self) -> None:
        """The pre-ADR-046 control: no segment on either side, and the node is
        still kept. A version that prefixed unconditionally would empty this."""
        nodes = [_file_node("src/x.py")]

        kept, _ = overlay_difference(nodes, [], project_relative(["src/x.py"], ""))

        assert [n.fqn for n in kept] == ["pid::file/src/x.py"]


def test_the_edge_type_is_importable() -> None:
    """A floor on the import, so a renamed model does not make the file above
    pass by never constructing anything."""
    assert EdgeData is not None
