"""Merging must not move knowledge between branches (D21).

The curator refuses to merge entries whose branch placement differs (ADR-061
§10), and since D19 it compares (repository, branch) pairs rather than bare
names. ``merge_knowledge`` — the tool the curator's own report tells a human to
use — knew nothing about branches at all: not one mention in the whole merge
path.

Reproduced live (2026-08-02, twelfth run) in three calls. An entry written on
``feat/rewind`` and visible only there was merged into a ``master``-anchored
entry; its body, including a line marked SECRET, became visible to every reader
in the repository, and the private original was soft-deleted. The same call
shape moves knowledge between REPOSITORIES just as easily.

The automated path being safer than the manual one is backwards: an agent
merges on judgement, and ``list_knowledge`` does not even show which branch an
entry lives on, so nothing warns it.

So the rule moves into the domain, where every caller inherits it — MCP, the UI,
the gateway and the curator alike. The curator loses nothing: it only ever
proposes merges within one placement, which is exactly what stays allowed.
"""
from __future__ import annotations

from graph_service.domain.knowledge.merge import branch_placement_conflict

A = "b2000000-0000-4000-8000-0000000000b2"
B = "b3000000-0000-4000-8000-0000000000b3"


def _rows(*pairs: tuple[str, str, str]) -> list[dict[str, object]]:
    """(fqn, repo_id, branch) triples as the anchor query returns them."""
    return [
        {"fqn": fqn, "repo_id": repo, "branch": branch}
        for fqn, repo, branch in pairs
    ]


class TestWhatMustBeRefused:
    def test_a_feature_branch_entry_into_a_base_one(self) -> None:
        """The live case: a private entry published to everyone."""
        conflict = branch_placement_conflict(
            "base",
            ["private"],
            _rows(("base", A, "master"), ("private", A, "feat/rewind")),
        )

        assert conflict
        assert "feat/rewind" in conflict

    def test_across_repositories(self) -> None:
        """Same branch NAME, different repositories — ADR-046's whole point,
        and D19's finding on the curator's side of the same rule."""
        conflict = branch_placement_conflict(
            "in_a",
            ["in_b"],
            _rows(("in_a", A, "feat/dual"), ("in_b", B, "feat/dual")),
        )

        assert conflict

    def test_a_placed_entry_into_an_unplaced_one(self) -> None:
        """"On no branch" is not "on every branch" — the same asymmetry the
        curator's key encodes."""
        conflict = branch_placement_conflict(
            "unplaced", ["placed"], _rows(("placed", A, "feat/x")),
        )

        assert conflict

    def test_one_bad_source_among_good_ones(self) -> None:
        conflict = branch_placement_conflict(
            "t",
            ["ok", "bad"],
            _rows(("t", A, "feat/x"), ("ok", A, "feat/x"), ("bad", A, "master")),
        )

        assert conflict
        assert "bad" in conflict

    def test_a_subset_is_not_the_same_placement(self) -> None:
        """A task branch spanning two repositories is not interchangeable with
        an entry living in only one of them."""
        conflict = branch_placement_conflict(
            "spanning",
            ["single"],
            _rows(
                ("spanning", A, "task/7"),
                ("spanning", B, "task/7"),
                ("single", A, "task/7"),
            ),
        )

        assert conflict


class TestWhatMustStillBeAllowed:
    def test_the_same_branch_in_the_same_repository(self) -> None:
        """Ordinary duplicate consolidation — what the curator proposes."""
        conflict = branch_placement_conflict(
            "t",
            ["s"],
            _rows(("t", A, "feat/x"), ("s", A, "feat/x")),
        )

        assert conflict == ""

    def test_two_entries_on_no_branch_at_all(self) -> None:
        """A project whose branches were never swept must stay curatable."""
        assert branch_placement_conflict("t", ["s"], []) == ""

    def test_a_spanning_pair_matches_itself(self) -> None:
        conflict = branch_placement_conflict(
            "t",
            ["s"],
            _rows(
                ("t", A, "task/7"), ("t", B, "task/7"),
                ("s", B, "task/7"), ("s", A, "task/7"),
            ),
        )

        assert conflict == ""

    def test_merging_several_sources_of_one_placement(self) -> None:
        conflict = branch_placement_conflict(
            "t",
            ["s1", "s2"],
            _rows(("t", A, "m"), ("s1", A, "m"), ("s2", A, "m")),
        )

        assert conflict == ""


class TestTheMessage:
    def test_it_names_both_placements(self) -> None:
        """A refusal a caller cannot act on is a dead end: it must say what to
        do instead, which is to write on the branch that needs it."""
        conflict = branch_placement_conflict(
            "base",
            ["private"],
            _rows(("base", A, "master"), ("private", A, "feat/rewind")),
        )

        assert "master" in conflict
        assert "feat/rewind" in conflict

    def test_it_distinguishes_the_same_name_in_two_repositories(self) -> None:
        """The refusal must not contradict itself.

        A branch name is not an identity across repositories (ADR-046), so two
        entries on a branch called ``hypo/x`` in different repositories are
        genuinely unmergeable — and the message said "the target is on hypo/x
        and … is on hypo/x". A reader learns nothing from that except that the
        tool looks broken, which is an invitation to retry (found end-to-end
        2026-08-05).

        The repository id is not pretty, but it is the difference, and it is
        what graph-service can say without leaving its own database.
        """
        conflict = branch_placement_conflict(
            "one",
            ["two"],
            _rows(("one", A, "hypo/x"), ("two", B, "hypo/x")),
        )

        assert conflict
        assert A in conflict
        assert B in conflict

    def test_it_stays_readable_when_the_names_already_differ(self) -> None:
        """The qualifier is for ambiguity, not decoration: the ordinary refusal
        must keep naming branches, not repository ids."""
        conflict = branch_placement_conflict(
            "base",
            ["private"],
            _rows(("base", A, "master"), ("private", A, "feat/rewind")),
        )

        assert A not in conflict
