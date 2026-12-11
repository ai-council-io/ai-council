"""A merge request's code is addressed by the forge's own ref, never by its source branch's name.

Measured 2026-09-28 on ``keycloak/keycloak``: 98 of the 100 most recently updated open pull
requests were opened from forks. Their ``head.ref`` names a branch of ANOTHER repository, so
Council, which looked the name up among the target repository's branches, answered "the graph
knows no branch" for every one of them — and two of them, opened from a fork's ``main``, were
taken for the target's own base line.

Both forges keep every merge request's head in the TARGET repository under a ref of their own
(``refs/pull/<n>/head``, ``refs/merge-requests/<iid>/head``); ``git ls-remote`` against keycloak
answered ``refs/pull/53258/head`` with exactly the fork's head commit. These tests hold the one
rule that turns that ref into a Council line, and back.
"""
from __future__ import annotations

import pytest
from ai_council_shared.merge_request_lines import (
    LOCAL_REF_NAMESPACE,
    change_named_by,
    fork_line_of,
    fork_shares_the_host,
    head_ref_of,
    line_of_head_ref,
    line_of_local_ref,
    listed_line,
    local_ref_of,
    merge_request_number,
    review_line,
)


class TestTheForgeNamesTheHeadRef:
    def test_github_keeps_a_pull_request_head_under_refs_pull(self) -> None:
        assert head_ref_of("github", 53258) == "refs/pull/53258/head"

    def test_gitlab_keeps_a_merge_request_head_under_refs_merge_requests(self) -> None:
        assert head_ref_of("gitlab", 9) == "refs/merge-requests/9/head"

    def test_a_provider_without_merge_request_heads_is_a_callers_mistake(self) -> None:
        with pytest.raises(ValueError, match="provider"):
            head_ref_of("local", 1)

    @pytest.mark.parametrize(("provider", "number"), [("github", 0), ("gitlab", -3)])
    def test_a_number_no_merge_request_can_have_names_no_ref(
        self, provider: str, number: int,
    ) -> None:
        """Read off a forge payload: one odd element must not cost the parse of a listing."""
        assert head_ref_of(provider, number) == ""


class TestTheLineIsTheRefWithoutItsFrame:
    @pytest.mark.parametrize(
        ("ref", "line"),
        [
            ("refs/pull/53258/head", "pull/53258"),
            ("refs/merge-requests/9/head", "merge-requests/9"),
        ],
    )
    def test_a_head_ref_names_its_line(self, ref: str, line: str) -> None:
        assert line_of_head_ref(ref) == line

    @pytest.mark.parametrize(
        "ref",
        [
            "refs/heads/pull/53258",       # a branch that merely looks like one
            "refs/pull/53258/merge",       # GitHub's test-merge ref is not the head
            "refs/pull/0/head",            # no merge request is number 0
            "refs/pull/12a/head",
            "refs/merge-requests//head",
            "",
        ],
    )
    def test_any_other_ref_is_refused_rather_than_guessed(self, ref: str) -> None:
        with pytest.raises(ValueError, match="head ref"):
            line_of_head_ref(ref)

    @pytest.mark.parametrize("line", ["pull/53258", "merge-requests/9"])
    def test_the_line_round_trips_through_the_clone_ref(self, line: str) -> None:
        ref = local_ref_of(line)

        assert ref == f"{LOCAL_REF_NAMESPACE}{line}"
        assert line_of_local_ref(ref) == line

    def test_a_ref_outside_the_namespace_is_not_a_merge_request_line(self) -> None:
        assert line_of_local_ref("refs/remotes/origin/pull/53258") == ""
        assert line_of_local_ref(f"{LOCAL_REF_NAMESPACE}feat/x") == ""

    def test_a_clone_ref_is_only_made_for_a_merge_request_line(self) -> None:
        with pytest.raises(ValueError, match="merge-request line"):
            local_ref_of("feat/x")


class TestWhichLineAMergeRequestIsReviewedOn:
    def test_a_merge_request_from_the_repository_itself_keeps_its_branch(self) -> None:
        """Its branch IS a line already, with its reviews, marks and knowledge on it."""
        line = review_line(
            source_branch="dependabot/npm_and_yarn/js/npm-dependencies-b98c4f30ad",
            source_is_fork=False,
            head_ref="refs/pull/53133/head",
        )

        assert line == "dependabot/npm_and_yarn/js/npm-dependencies-b98c4f30ad"

    def test_a_merge_request_from_a_fork_is_reviewed_on_its_own_line(self) -> None:
        line = review_line(
            source_branch="issues/53219-Marking-Client-Registration-Providers-As-Deprecated",
            source_is_fork=True,
            head_ref="refs/pull/53258/head",
        )

        assert line == "pull/53258"

    def test_two_forks_opened_from_main_do_not_become_the_base_line(self) -> None:
        """#52892 and #53203, both from a fork's `main`, were one card pointing at keycloak's own."""
        first = review_line(source_branch="main", source_is_fork=True, head_ref="refs/pull/52892/head")
        second = review_line(source_branch="main", source_is_fork=True, head_ref="refs/pull/53203/head")

        assert {first, second} == {"pull/52892", "pull/53203"}

    def test_a_fork_whose_forge_gave_no_head_ref_has_no_line_rather_than_its_branch(self) -> None:
        """The source branch of a fork names nothing in this repository: better no line than a wrong one."""
        assert review_line(source_branch="main", source_is_fork=True, head_ref="") == ""


class TestAForgeThatKeepsNoHeadRefInTheTarget:
    """Bitbucket keeps no documented ref for a pull request's head in the target (ADR-213).

    Cloud has none at all; Data Center's ``refs/pull-requests/<n>/from`` is called an internal
    detail, updated when Bitbucket chooses. The head is fetched from the fork it lives in, and the
    line is named by the forge's prefix and the number — only when the adapter could name that fork.
    """

    def test_bitbucket_names_a_fork_line_by_its_number(self) -> None:
        assert fork_line_of("bitbucket", 7) == "pull-requests/7"

    def test_every_forge_names_its_fork_lines_the_same_way(self) -> None:
        """One grammar per forge: the line of a head ref and the line of a number agree."""
        assert fork_line_of("github", 53258) == line_of_head_ref(head_ref_of("github", 53258))
        assert fork_line_of("gitlab", 9) == line_of_head_ref(head_ref_of("gitlab", 9))

    @pytest.mark.parametrize("number", [0, -1])
    def test_a_number_no_merge_request_can_have_names_no_line(self, number: int) -> None:
        assert fork_line_of("bitbucket", number) == ""

    def test_a_provider_that_is_not_a_forge_is_a_callers_mistake(self) -> None:
        with pytest.raises(ValueError, match="provider"):
            fork_line_of("local", 1)

    def test_the_fork_line_is_taken_where_the_forge_named_no_head_ref(self) -> None:
        line = review_line(
            source_branch="main", source_is_fork=True, head_ref="", fork_line="pull-requests/7",
        )

        assert line == "pull-requests/7"
        assert merge_request_number(line) == 7

    def test_a_head_ref_outranks_a_fork_line(self) -> None:
        """Where the target keeps the head, that is where it is reviewed from."""
        line = review_line(
            source_branch="main", source_is_fork=True, head_ref="refs/pull/9/head",
            fork_line="pull-requests/7",
        )

        assert line == "pull/9"

    @pytest.mark.parametrize("fork_line", ["main", "feat/x", "pull-requests/0", "pull-requests/x"])
    def test_a_fork_line_that_is_not_a_merge_request_line_is_refused(self, fork_line: str) -> None:
        """Not repaired into a branch name: a fork's line must never name a branch of the target."""
        assert review_line(
            source_branch="main", source_is_fork=True, head_ref="", fork_line=fork_line,
        ) == ""

    def test_a_merge_request_from_the_repository_itself_ignores_a_fork_line(self) -> None:
        assert review_line(
            source_branch="feat/x", source_is_fork=False, head_ref="", fork_line="pull-requests/7",
        ) == "feat/x"


class TestTheLineOfAListedMergeRequest:
    """What a consumer of a forge listing reviews a merge request on (ADR-181).

    The listing carries ``line`` from forge-service, which computes it with :func:`review_line`.
    A peer older than that field sends no line — and every merge request it lists was, in its
    world, reviewed on its source branch. A NEW peer that sends no line for a fork means "this
    merge request has no line", and falling back to the fork's branch name would bring back the
    exact defect this module exists to remove.
    """

    def test_the_line_the_forge_service_named_is_taken_as_it_is(self) -> None:
        assert listed_line(line="pull/53258", source_branch="main", source_is_fork=True) == "pull/53258"

    def test_a_merge_request_from_the_repository_itself_is_on_its_branch(self) -> None:
        assert listed_line(line="feat/x", source_branch="feat/x", source_is_fork=False) == "feat/x"

    def test_a_peer_older_than_the_line_field_is_read_on_the_source_branch(self) -> None:
        assert listed_line(line="", source_branch="feat/x", source_is_fork=False) == "feat/x"

    def test_a_fork_without_a_line_has_none_rather_than_its_branch_name(self) -> None:
        assert listed_line(line="", source_branch="main", source_is_fork=True) == ""


class TestTheNumberIsReadBackFromTheLine:
    @pytest.mark.parametrize(
        ("line", "number"),
        [
            ("pull/53258", 53258), ("merge-requests/9", 9), ("pull-requests/7", 7),
            ("feat/x", 0), ("pull/x", 0), ("", 0),
        ],
    )
    def test_only_a_merge_request_line_carries_a_number(self, line: str, number: int) -> None:
        assert merge_request_number(line) == number


class TestAForkIsFetchedOnlyOnTheRepositorysOwnHost:
    """The credential Council mints is the repository's: sent with a fetch to another host it
    would be handed to whoever answers there (ADR-213)."""

    @pytest.mark.parametrize(
        ("fork", "repository"),
        [
            ("https://bitbucket.org/alice/widgets.git", "https://bitbucket.org/acme/widgets.git"),
            ("https://BitBucket.ORG/alice/widgets.git", "https://bitbucket.org/acme/widgets.git"),
            ("https://jdoe@git.example.test/scm/~alice/w.git", "https://git.example.test/scm/prj/w.git"),
            ("https://git.example.test:443/scm/~a/w.git", "https://git.example.test/scm/prj/w.git"),
            ("http://git.example.test:7990/scm/~a/w.git", "http://git.example.test:7990/scm/prj/w.git"),
        ],
    )
    def test_the_same_scheme_host_and_port_is_the_same_host(self, fork: str, repository: str) -> None:
        assert fork_shares_the_host(fork, repository)

    @pytest.mark.parametrize(
        ("fork", "repository"),
        [
            ("https://evil.example.test/alice/widgets.git", "https://bitbucket.org/acme/widgets.git"),
            ("https://bitbucket.org.evil.test/a/w.git", "https://bitbucket.org/acme/widgets.git"),
            ("http://bitbucket.org/alice/widgets.git", "https://bitbucket.org/acme/widgets.git"),
            ("https://git.example.test:8443/a/w.git", "https://git.example.test/prj/w.git"),
            ("ssh://git@bitbucket.org/alice/widgets.git", "ssh://git@bitbucket.org/acme/widgets.git"),
            ("git@bitbucket.org:alice/widgets.git", "https://bitbucket.org/acme/widgets.git"),
            ("https://bitbucket.org/alice/widgets.git", ""),
            ("", "https://bitbucket.org/acme/widgets.git"),
        ],
        ids=["other-host", "suffix-host", "other-scheme", "other-port", "ssh", "scp-form", "unknown-repo", "no-fork"],
    )
    def test_anything_else_is_refused(self, fork: str, repository: str) -> None:
        """An address that cannot be read is no evidence, so it is refused too."""
        assert not fork_shares_the_host(fork, repository)


class TestALineIsNamedAsItsForgeNamesTheChange:
    """A sentence a person reads names the change the way the forge's own page does."""

    @pytest.mark.parametrize(
        ("line", "named"),
        [
            ("pull-requests/7", "pull request #7"),
            ("merge-requests/9", "merge request !9"),
            ("pull/53258", "pull request #53258"),
            ("feat/x", ""),
            ("pull-requests/0", ""),
        ],
    )
    def test_the_line_s_prefix_names_its_forge(self, line: str, named: str) -> None:
        assert change_named_by(line) == named
