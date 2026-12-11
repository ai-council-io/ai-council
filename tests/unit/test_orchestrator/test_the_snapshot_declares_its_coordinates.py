"""Which coordinate system a task snapshot arrived in, decided from the ARTIFACT (D2).

The base graph is analysed from the project root, so a base file is
``app/src/x.py``. A task snapshot arrives from the VM in one of two layouts and
the agent decides which: on a CONTAINER stand it prefixes its own arcnames with
each repository's name, and on a LEGACY stand — one repository, so the stand
directory IS the repository — it cannot, and the tar is flat.

Council must therefore add a segment sometimes and never twice. The rule reads
the tar that actually arrived rather than re-deriving the agent's
``multi_repo_mode = len(inp.repos) >= 2``: a second copy of one rule is the shape
this change collapsed twice already, and here its failure is silent —
``overlay_difference`` keeps a node only when its path is IN the changed set, so
a segment too few or too many yields an EMPTY overlay, which every reader
downstream reads as "this task changed nothing".

Measured on the live graph the day this landed: 0 of 33 132 branch-overlay paths
matched a base path verbatim, 30 800 (92.9%) matched after ONE segment. Task
overlays were 0 of 293 534 nodes, so the task road has no live population to
check against and the rule is pinned here instead.
"""

from __future__ import annotations

from orchestrator_service.activities.task_analysis import repo_segment_for_snapshot


class TestAContainerStand:
    """The agent already prefixed. Adding a second segment is the mirror defect."""

    def test_a_top_level_entry_that_names_a_repository_owes_nothing(self) -> None:
        rooting = repo_segment_for_snapshot(
            ["api/src/app.py", "web/index.html", "CLAUDE.md"], ["api", "web"],
        )

        assert rooting.segment == ""
        assert "already" in rooting.reason

    def test_one_repository_of_several_is_enough(self) -> None:
        """A stand whose second repository has no changed files still carries
        the first one's name, and that is the whole evidence needed: the agent
        prefixes every repository or none."""
        rooting = repo_segment_for_snapshot(["api/src/app.py"], ["api", "web"])

        assert rooting.segment == ""


class TestALegacyStand:
    """One repository, a flat tar, and a base graph that carries the name."""

    def test_the_single_repository_is_the_missing_segment(self) -> None:
        rooting = repo_segment_for_snapshot(
            ["src/app.py", "README.md"], ["big-crm"],
        )

        assert rooting.segment == "big-crm"
        assert "legacy" in rooting.reason

    def test_a_directory_that_is_not_a_repository_does_not_count(self) -> None:
        """The discriminating input. A flat tar whose first entry happens to be
        a directory (``src/``) must not read as "already prefixed" — membership
        in the project's repositories is the test, never the SHAPE of a path.
        """
        rooting = repo_segment_for_snapshot(["src/app.py"], ["app"])

        assert rooting.segment == "app"


class TestNothingIsOwed:
    """Two different reasons for an empty answer, and they are not one fact."""

    def test_a_project_whose_clone_root_is_the_repository(self) -> None:
        """Measured live: 1 of 11 projects is this shape, its base flat because
        the clone root IS the repository. Prefixing there would put the overlay
        one segment ahead of a base that has none."""
        rooting = repo_segment_for_snapshot(["src/app.py"], [""])

        assert rooting.segment == ""
        assert "clone root" in rooting.reason

    def test_no_repositories_at_all(self) -> None:
        assert repo_segment_for_snapshot(["src/app.py"], []).segment == ""

    def test_an_unreadable_tar_owes_nothing(self) -> None:
        """``_tar_top_level_names`` answers ``[]`` when the bytes cannot be
        read, and that must not become "prefix with the only repository" — the
        tar may well be a container stand's."""
        assert repo_segment_for_snapshot([], ["api", "web"]).segment == ""


class TestTheUndecidableCase:
    def test_several_repositories_and_no_match_says_so(self) -> None:
        """A multi-repo project whose tar names none of its repositories cannot
        be placed, and guessing writes an overlay in coordinates nothing reads.
        The reason has to SAY that: an empty segment here means "we could not
        tell", not "nothing was owed", and those are different facts about the
        overlay that follows.
        """
        rooting = repo_segment_for_snapshot(["src/app.py"], ["api", "web"])

        assert rooting.segment == ""
        assert "undecidable" in rooting.reason
        assert "2 repositories" in rooting.reason


def test_the_four_answers_are_told_apart_by_their_reason() -> None:
    """The floor. Every branch above returns ``""`` except one, so a rule that
    always answered ``""`` would pass most of this file; what separates them is
    the sentence, and two branches sharing one would be indistinguishable to
    whoever reads the log line."""
    reasons = {
        repo_segment_for_snapshot(["api/x"], ["api", "web"]).reason,
        repo_segment_for_snapshot(["x"], ["api"]).reason,
        repo_segment_for_snapshot(["x"], [""]).reason,
        repo_segment_for_snapshot(["x"], ["api", "web"]).reason,
    }

    assert len(reasons) == 4, f"two branches say the same thing: {sorted(reasons)}"
