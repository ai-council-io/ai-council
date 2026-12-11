"""Branch reading and parent inference, against REAL git repositories.

A fake git would prove nothing here: every claim is about what git actually
reports — which refs a clone has, where two histories join, how far a branch has
travelled since. The repositories are built in ``tmp_path`` and cost milliseconds.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.ancestry import (
    ANCESTOR,
    ANCESTRY_UNKNOWN,
    NOT_ANCESTOR,
    commit_ancestry,
    merged_into,
)
from ai_council_shared.git_branches.changes import changed_paths
from ai_council_shared.git_branches.content_merges import content_merged_into
from ai_council_shared.git_branches.export import export_tree
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import ReachabilityIndex, build_reachability_index
from ai_council_shared.git_branches.refs import BranchRef, checked_out_branch, deletions_to_defer, list_branches


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")


def _commit(repo: Path, message: str) -> str:
    (repo / "f.txt").write_text(message)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _commit_file(repo: Path, name: str, message: str) -> str:
    """Commit a NAMED file — merges in these tests must not be conflicts."""
    (repo / name).write_text(message)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _clone(src: Path, dst: Path) -> Path:
    subprocess.run(  # noqa: S603
        ["git", "clone", "-q", str(src), str(dst)],  # noqa: S607
        check=True, capture_output=True,
    )
    return dst


async def _refs(repo: Path, *names: str) -> list[BranchRef]:
    """Name → the ref git actually has, tip and all.

    Deliberately built from :func:`list_branches` rather than hand-written: it is
    the only way these tests exercise the real pairing the sweep uses. A name
    that the repository does not have becomes a ref with no tip — what a caller
    sees for a branch deleted between listing and inspection.
    """
    found = {b.name: b for b in (await list_branches(repo)).refs}
    return [found.get(n, BranchRef(name=n, tip_sha="")) for n in names]


async def _ref(repo: Path, name: str) -> BranchRef:
    return (await _refs(repo, name))[0]


async def _index(repo: Path) -> ReachabilityIndex:
    """The sweep's own shape: one index over every branch the repository lists."""
    return await build_reachability_index(repo, (await list_branches(repo)).refs)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    _init(r)
    return r


class TestListBranches:
    async def test_it_reports_local_heads_with_their_tips(self, repo: Path) -> None:
        sha = _commit(repo, "one")
        refs = (await list_branches(repo)).refs
        assert [(r.name, r.tip_sha) for r in refs] == [("main", sha)]

    async def test_the_tip_commit_date_travels_in_canonical_utc(self, repo: Path) -> None:
        """It is what an automatic overlay refresh uses to tell a branch somebody works on
        from one a mirror has carried untouched for years (AF-63).

        Canonical UTC rather than git's own offset form, because readers compare these as
        STRINGS: `+03:00` sorts after a `Z` value three hours older, which puts a branch on the
        wrong side of any activity window.
        """
        _commit(repo, "one")
        [ref] = (await list_branches(repo)).refs
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ref.tip_committed_at), (
            ref.tip_committed_at
        )

    async def test_a_repository_with_no_commits_is_not_an_error(
        self, repo: Path,
    ) -> None:
        """A freshly-cloned empty repository is a valid state — ADR-046 gives it a
        node on purpose."""
        assert (await list_branches(repo)).refs == []

    async def test_branches_come_back_sorted(self, repo: Path) -> None:
        _commit(repo, "one")
        for name in ("feat/z", "feat/a"):
            _git(repo, "branch", name)
        assert [b.name for b in (await list_branches(repo)).refs] == [
            "feat/a", "feat/z", "main",
        ]

    async def test_a_clone_sees_branches_it_has_not_checked_out(
        self, tmp_path: Path, repo: Path,
    ) -> None:
        """The case that makes reading only local heads useless: a Council-side
        clone checks out ONE branch, every other lives under refs/remotes/origin.
        """
        _commit(repo, "one")
        _git(repo, "branch", "feat/x")
        _git(repo, "branch", "feat/y")

        clone = tmp_path / "clone"
        subprocess.run(  # noqa: S603
            ["git", "clone", "-q", str(repo), str(clone)],  # noqa: S607
            check=True, capture_output=True,
        )
        names = [b.name for b in (await list_branches(clone)).refs]
        assert names == ["feat/x", "feat/y", "main"]

    async def test_origin_head_is_not_a_branch(
        self, tmp_path: Path, repo: Path,
    ) -> None:
        """`origin/HEAD` is a symbolic alias for the default branch. Left in, every
        clone would grow a phantom branch named HEAD."""
        _commit(repo, "one")
        clone = tmp_path / "clone"
        subprocess.run(  # noqa: S603
            ["git", "clone", "-q", str(repo), str(clone)],  # noqa: S607
            check=True, capture_output=True,
        )
        names = [b.name for b in (await list_branches(clone)).refs]
        # BOTH spellings: `refname:short` renders refs/remotes/origin/HEAD as
        # plain "origin", so a filter written against "HEAD" looks right and lets
        # a phantom branch through. That is the bug this assertion caught.
        assert "HEAD" not in names
        assert "origin" not in names
        assert names == ["main"]

    async def test_a_directory_that_is_not_a_repository_yields_nothing(
        self, tmp_path: Path,
    ) -> None:
        """Degrade, do not raise: a caller sweeping a multi-repo project root must
        not lose every repository because one is unreadable."""
        plain = tmp_path / "plain"
        plain.mkdir()
        assert (await list_branches(plain)).refs == []


class TestInferParent:
    async def test_the_default_branch_has_no_parent(self, repo: Path) -> None:
        _commit(repo, "one")
        parent, inferred = await infer_parent(
            repo,
            branch=await _ref(repo, "main"),
            candidates=await _refs(repo, "main"),
            default_branch="main",
            index=await _index(repo),
        )
        assert (parent, inferred) == ("", False)

    async def test_a_branch_cut_from_the_default_points_at_it(
        self, repo: Path,
    ) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        parent, inferred = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/x"),
            candidates=await _refs(repo, "main", "feat/x"),
            default_branch="main",
            index=await _index(repo),
        )
        assert parent == "main"
        assert inferred is True, "git cannot KNOW this — the flag must say so"

    async def test_a_branch_cut_from_a_branch_prefers_the_closer_fork(
        self, repo: Path,
    ) -> None:
        """The reason a flat 'everything descends from main' model does not work:
        a stack of task branches is normal."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/a")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "-b", "feat/a1")
        _commit(repo, "three")

        parent, _ = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/a1"),
            candidates=await _refs(repo, "main", "feat/a", "feat/a1"),
            default_branch="main",
            index=await _index(repo),
        )
        assert parent == "feat/a"

    async def test_the_default_branch_wins_a_tie(self, repo: Path) -> None:
        """Two candidates at the same commit are indistinguishable by merge-base.
        Preferring the default branch is the likelier reading of reality and, more
        importantly, is stable — the same repository must not produce a different
        answer on the next sync."""
        _commit(repo, "one")
        _git(repo, "branch", "aaa-other")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")

        parent, inferred = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/x"),
            candidates=await _refs(repo, "aaa-other", "main", "feat/x"),
            default_branch="main",
            index=await _index(repo),
        )
        assert parent == "main"
        assert inferred is True

    async def test_a_tie_without_a_default_branch_is_still_deterministic(
        self, repo: Path,
    ) -> None:
        """Two syncs of an unchanged repository must not disagree."""
        _commit(repo, "one")
        _git(repo, "branch", "bbb")
        _git(repo, "branch", "aaa")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")

        first, _ = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/x"),
            candidates=await _refs(repo, "bbb", "aaa"),
            default_branch="",
            index=await _index(repo),
        )
        second, _ = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/x"),
            candidates=await _refs(repo, "aaa", "bbb"),
            default_branch="",
            index=await _index(repo),
        )
        assert first == second == "aaa"

    async def test_an_unrelated_history_is_not_a_parent(
        self, repo: Path,
    ) -> None:
        """Two roots share no merge-base. Returning one anyway would invent a
        visibility path that does not exist."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "--orphan", "island")
        _commit(repo, "island")

        parent, inferred = await infer_parent(
            repo,
            branch=await _ref(repo, "island"),
            candidates=await _refs(repo, "main"),
            default_branch="main",
            index=await _index(repo),
        )
        assert (parent, inferred) == ("", False)

    async def test_a_branch_with_no_candidates_has_no_parent(
        self, repo: Path,
    ) -> None:
        _commit(repo, "one")
        parent, inferred = await infer_parent(
            repo,
            branch=await _ref(repo, "main"),
            candidates=[],
            default_branch="stable",
            index=await _index(repo),
        )
        assert (parent, inferred) == ("", False)

    async def test_a_missing_ref_does_not_break_the_sweep(
        self, repo: Path,
    ) -> None:
        """Branches are enumerated and then inspected one by one; one deleted in
        between must cost that candidate, not the whole answer."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")

        parent, _ = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/x"),
            candidates=await _refs(repo, "gone-since-we-listed", "main"),
            default_branch="main",
            index=await _index(repo),
        )
        assert parent == "main"


    async def test_a_clone_infers_parents_for_branches_it_never_checked_out(
        self, tmp_path: Path, repo: Path,
    ) -> None:
        """The shape every real sweep has, and the one that was broken.

        A Council-side clone has ONE local head; every other branch lives under
        ``refs/remotes/origin``, where its bare name is not a revision git can
        resolve. Asking ``merge-base feat/x main`` there fails per pair, and a
        failed pair is indistinguishable from unrelated histories — so the first
        live sweep wrote 45 branches with no parent at all and reported success
        (2026-08-01).
        """
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")

        clone = _clone(repo, tmp_path / "clone")
        assert _git(clone, "for-each-ref", "--format=%(refname)", "refs/heads") == (
            "refs/heads/main"
        ), "the premise: only the checked-out branch has a local head"

        parent, inferred = await infer_parent(
            clone,
            branch=await _ref(clone, "feat/x"),
            candidates=await _refs(clone, "main", "feat/x"),
            default_branch="main",
            index=await _index(clone),
        )
        assert (parent, inferred) == ("main", True)

    async def test_a_candidate_with_no_tip_is_skipped_not_guessed_at(
        self, repo: Path,
    ) -> None:
        """A branch registered before its first commit has no tip yet (that is
        what ``register_task_branch`` writes). It cannot be a merge-base and must
        not cost the branches that can."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")

        parent, _ = await infer_parent(
            repo,
            branch=await _ref(repo, "feat/x"),
            candidates=[BranchRef("not-yet-committed", ""), *await _refs(repo, "main")],
            default_branch="main",
            index=await _index(repo),
        )
        assert parent == "main"


class TestMergedInto:
    """The case ADR-061 §8 calls free — and which still has to be noticed."""

    async def test_a_merged_branch_is_reported(self, repo: Path) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feat/x")

        assert await merged_into(
            repo, target=await _ref(repo, "main"), candidates=["feat/x", "main"],
        ) == ["feat/x"]

    async def test_an_unmerged_branch_is_not(self, repo: Path) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")

        assert await merged_into(
            repo, target=await _ref(repo, "main"), candidates=["feat/x"],
        ) == []

    async def test_a_branch_is_not_merged_into_itself(self, repo: Path) -> None:
        """Trivially reachable from itself — reporting it would produce a
        self-edge the graph explicitly rejects."""
        _commit(repo, "one")
        assert await merged_into(
            repo, target=await _ref(repo, "main"), candidates=["main"],
        ) == []

    async def test_a_fast_forward_merge_counts(self, repo: Path) -> None:
        """No merge commit exists, but the branch's commits ARE ancestors of the
        target — which is the whole definition."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--ff-only", "feat/x")

        assert await merged_into(
            repo, target=await _ref(repo, "main"), candidates=["feat/x"],
        ) == [
            "feat/x",
        ]

    async def test_a_squash_merge_is_deliberately_not_detected_here(self, repo: Path) -> None:
        """Deliberate, and the reason B3.2 exists: a squash produces a NEW commit
        with different content-identity, so the source's own commits never become
        ancestors. Reachability cannot see it, and pretending otherwise here would
        hide the gap instead of closing it."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--squash", "feat/x")
        _git(repo, "commit", "-q", "-m", "squashed")

        assert await merged_into(
            repo, target=await _ref(repo, "main"), candidates=["feat/x"],
        ) == []

    async def test_a_clone_sees_merges_of_branches_it_never_checked_out(
        self, tmp_path: Path, repo: Path,
    ) -> None:
        """The realistic shape: Council's clone has one local head and everything
        else under refs/remotes/origin."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feat/x")

        clone = tmp_path / "clone"
        subprocess.run(  # noqa: S603
            ["git", "clone", "-q", str(repo), str(clone)],  # noqa: S607
            check=True, capture_output=True,
        )
        assert await merged_into(
            clone, target=await _ref(clone, "main"), candidates=["feat/x"],
        ) == ["feat/x"]

    async def test_a_target_that_is_not_checked_out_still_answers(
        self, tmp_path: Path, repo: Path,
    ) -> None:
        """Every branch is asked about as a target (a stack of task branches
        merges into its parent long before anything reaches main). In a clone all
        but one of those targets is remote-only, and ``--merged <name>`` fails
        there — quietly, as an empty list, which reads as "nothing was merged"."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/base")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "-b", "feat/child")
        _commit(repo, "three")
        _git(repo, "checkout", "-q", "feat/base")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feat/child")
        _git(repo, "checkout", "-q", "main")

        clone = _clone(repo, tmp_path / "clone")

        merged = await merged_into(
            clone,
            target=await _ref(clone, "feat/base"),
            candidates=["feat/child", "main"],
        )
        assert "feat/child" in merged
        # ``main`` is in there too, and correctly so by this function's rule: its
        # tip IS reachable from feat/base, which was cut from it. Reachability
        # cannot tell "was merged in" from "was branched off" — a fast-forward
        # merge has exactly the same shape. Deciding which of the two a given
        # pair is needs the parent chain, which lives one level up; the sweep
        # drops the ancestor edges there (``_merges_from_git``).
        assert "main" in merged

    async def test_an_unreadable_repository_yields_nothing(
        self, tmp_path: Path,
    ) -> None:
        plain = tmp_path / "plain"
        plain.mkdir()
        assert await merged_into(
            plain, target=BranchRef("main", "deadbeef"), candidates=["x"],
        ) == []


class TestContentMergedInto:
    """The one case with no trace in the forge or in history (ADR-061 §8): a
    human squashes or rebases locally and pushes."""

    async def test_a_single_commit_squash_is_caught(self, repo: Path) -> None:
        """The ordinary shape of an agent's task branch."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--squash", "feat/x")
        _git(repo, "commit", "-q", "-m", "squashed")

        assert (await content_merged_into(
            repo,
            target=await _ref(repo, "main"),
            candidates=await _refs(repo, "feat/x"),
        )).merged == ["feat/x"]

    async def test_a_multi_commit_squash_is_deliberately_missed(self, repo: Path) -> None:
        """Verified against real git rather than assumed (2026-08-02): the
        combined patch has a different patch-id from every original, so
        ``git cherry`` reports them all missing.

        The gap is left open on purpose. Missing a merge leaves the branch name
        as the handle, which ADR-061 §8 already names as the last resort;
        inventing one would publish a feature branch's knowledge to everyone. A
        fuzzier test that is sometimes wrong in the second direction would be
        worse than this one being silent."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/multi")
        _commit(repo, "two")
        _commit(repo, "three")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--squash", "feat/multi")
        _git(repo, "commit", "-q", "-m", "squashed")

        assert (await content_merged_into(
            repo,
            target=await _ref(repo, "main"),
            candidates=await _refs(repo, "feat/multi"),
        )).merged == []

    async def test_an_unmerged_branch_is_not_reported(self, repo: Path) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")
        _git(repo, "checkout", "-q", "main")

        assert (await content_merged_into(
            repo,
            target=await _ref(repo, "main"),
            candidates=await _refs(repo, "feat/x"),
        )).merged == []

    async def test_a_branch_with_nothing_of_its_own_is_not_a_content_merge(
        self, repo: Path,
    ) -> None:
        """Plain reachability already covers it. Reporting it here would produce
        a second, duplicate merge edge for the same fact."""
        _commit(repo, "one")
        _git(repo, "branch", "feat/same")

        assert (await content_merged_into(
            repo,
            target=await _ref(repo, "main"),
            candidates=await _refs(repo, "feat/same"),
        )).merged == []

    async def test_a_branch_is_not_content_merged_into_itself(
        self, repo: Path,
    ) -> None:
        _commit(repo, "one")
        assert (await content_merged_into(
            repo,
            target=await _ref(repo, "main"),
            candidates=await _refs(repo, "main"),
        )).merged == []


class TestChangedPaths:
    """Two different questions during an overlay recompute (B4.4): what the
    branch differs by, and what changed since the last recompute. Conflating
    them corrupts the overlay."""

    async def test_it_lists_what_the_branch_differs_by(self, repo: Path) -> None:
        _commit(repo, "one")
        base = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        (repo / "a.txt").write_text("a")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "add a")
        head = _git(repo, "rev-parse", "HEAD")

        assert await changed_paths(repo, base=base, head=head) == ["a.txt"]

    async def test_the_two_questions_give_different_answers(
        self, repo: Path,
    ) -> None:
        """The trap. Using "since the last recompute" as the prune keep-set
        would delete everything the branch changed BEFORE this push — the
        overlay would shrink to the last commit and forget the rest."""
        _commit(repo, "one")
        base = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        (repo / "first.txt").write_text("1")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "first")
        watermark = _git(repo, "rev-parse", "HEAD")
        (repo / "second.txt").write_text("2")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "second")
        head = _git(repo, "rev-parse", "HEAD")

        whole_branch = await changed_paths(repo, base=base, head=head)
        since_last = await changed_paths(repo, base=watermark, head=head)

        assert sorted(whole_branch) == ["first.txt", "second.txt"]
        assert since_last == ["second.txt"]

    async def test_a_rename_reports_both_paths(self, repo: Path) -> None:
        """The old path's nodes must LEAVE the overlay and the new path's must
        enter it; a rename reported as one entry would leave the old behind."""
        (repo / "old.txt").write_text("x")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "one")
        base = _git(repo, "rev-parse", "HEAD")
        _git(repo, "mv", "old.txt", "new.txt")
        _git(repo, "commit", "-q", "-m", "rename")
        head = _git(repo, "rev-parse", "HEAD")

        assert sorted(await changed_paths(repo, base=base, head=head)) == [
            "new.txt", "old.txt",
        ]

    async def test_identical_commits_differ_by_nothing(self, repo: Path) -> None:
        sha = _commit(repo, "one")
        assert await changed_paths(repo, base=sha, head=sha) == []

    async def test_a_missing_commit_yields_nothing(self, repo: Path) -> None:
        _commit(repo, "one")
        assert await changed_paths(repo, base="nope", head="HEAD") == []

    async def test_a_half_specified_range_yields_nothing(self, repo: Path) -> None:
        sha = _commit(repo, "one")
        assert await changed_paths(repo, base="", head=sha) == []


class TestExportTree:
    """Reaching a branch's tree without touching the working copy (B4.4)."""

    async def test_it_materialises_a_branch_that_is_not_checked_out(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        """The whole reason this exists: a Council-side clone has ONE branch
        checked out and analysis reads it continuously, so `git checkout` to
        reach another branch would race a running analysis."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        (repo / "only-on-branch.txt").write_text("x")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "two")
        _git(repo, "checkout", "-q", "main")

        dest = tmp_path / "export"
        assert await export_tree(repo, "feat/x", dest) is True
        assert (dest / "only-on-branch.txt").exists()

    async def test_the_working_copy_is_left_alone(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        (repo / "branch-only.txt").write_text("x")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "two")
        _git(repo, "checkout", "-q", "main")

        await export_tree(repo, "feat/x", tmp_path / "export")

        assert not (repo / "branch-only.txt").exists()
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"

    async def test_a_commit_sha_works_as_well_as_a_name(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        """The recompute holds tips as SHAs, and a bare branch name does not
        resolve in a clone anyway (see BranchRef)."""
        sha = _commit(repo, "one")

        dest = tmp_path / "export"
        assert await export_tree(repo, sha, dest) is True
        assert (dest / "f.txt").read_text() == "one"

    async def test_an_unknown_commit_fails_rather_than_half_exporting(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        _commit(repo, "one")
        dest = tmp_path / "export"

        assert await export_tree(repo, "nope", dest) is False
        assert list(dest.iterdir()) == []

    async def test_an_empty_commit_is_refused(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        assert await export_tree(repo, "", tmp_path / "export") is False


class TestCheckedOutBranch:
    """What analysis actually reads is what the base graph describes (B4.5)."""

    async def test_it_names_the_current_branch(self, repo: Path) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")

        assert await checked_out_branch(repo) == "feat/x"

    async def test_it_is_not_the_default_branch_by_assumption(
        self, repo: Path,
    ) -> None:
        """The whole point: a local project is a symlink to the user's live
        working copy, and they may be standing anywhere."""
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/x")
        _commit(repo, "two")

        assert await checked_out_branch(repo) != "main"

    async def test_a_detached_head_names_nothing(self, repo: Path) -> None:
        """A commit is not a branch, and naming it would invent one."""
        sha = _commit(repo, "one")
        _git(repo, "checkout", "-q", sha)

        assert await checked_out_branch(repo) == ""

    async def test_an_unreadable_repository_names_nothing(
        self, tmp_path: Path,
    ) -> None:
        assert await checked_out_branch(tmp_path / "nope") == ""


class TestAMergeTargetIsNotAParent:
    """A branch you merged INTO is downstream, not upstream (E2E, D2 follow-up).

    Found live on `git_test`: after `e2e/alice` was merged into `e2e/bob`, bob
    contained alice entirely, so `merge-base(alice, bob) == alice.tip` and the
    distance came out 0 — the best possible rank. alice's parent became bob, and
    bob's became alice: a two-branch cycle that reached neither `master` nor
    anything above it.

    The visibility consequence was real, not cosmetic: reachability walks
    `BRANCHED_FROM` upward, so alice could read bob's knowledge (which was never
    merged into alice) and BOTH lost sight of master's.

    Distance 0 alone cannot be the rule, though — a branch created at its
    parent's tip and not yet committed to has distance 0 as well, and there the
    candidate IS the parent. What separates them is whether the candidate has
    moved on independently.
    """

    async def test_a_branch_that_absorbed_me_is_not_my_parent(
        self, repo: Path,
    ) -> None:
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "alice")
        _commit_file(repo, "alice.txt", "alice-work")
        _git(repo, "checkout", "-q", "-b", "bob", "main")
        _commit_file(repo, "bob.txt", "bob-work")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge alice", "alice")

        refs = (await list_branches(repo)).refs
        alice = next(r for r in refs if r.name == "alice")
        parent, inferred = await infer_parent(
            repo, branch=alice, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent == "main"
        assert inferred is True

    async def test_the_merge_target_keeps_its_own_parent(
        self, repo: Path,
    ) -> None:
        """The rule must not make bob parentless in the process."""
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "alice")
        _commit_file(repo, "alice.txt", "alice-work")
        _git(repo, "checkout", "-q", "-b", "bob", "main")
        _commit_file(repo, "bob.txt", "bob-work")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge alice", "alice")

        refs = (await list_branches(repo)).refs
        bob = next(r for r in refs if r.name == "bob")
        parent, _inferred = await infer_parent(
            repo, branch=bob, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent in {"main", "alice"}

    async def test_a_fresh_branch_still_finds_its_parent(
        self, repo: Path,
    ) -> None:
        """The case distance-0 must keep serving: cut from main, nothing
        committed yet. Excluding every zero would leave it parentless."""
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "feat/fresh")

        refs = (await list_branches(repo)).refs
        fresh = next(r for r in refs if r.name == "feat/fresh")
        parent, _inferred = await infer_parent(
            repo, branch=fresh, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent == "main"

    async def test_the_cycle_is_gone(self, repo: Path) -> None:
        """The property that actually mattered: neither branch may name the
        other, because that is what stranded both away from main."""
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "alice")
        _commit_file(repo, "alice.txt", "alice-work")
        _git(repo, "checkout", "-q", "-b", "bob", "main")
        _commit_file(repo, "bob.txt", "bob-work")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge alice", "alice")

        refs = (await list_branches(repo)).refs
        parents = {}
        for name in ("alice", "bob"):
            ref = next(r for r in refs if r.name == name)
            parents[name], _ = await infer_parent(
                repo, branch=ref, candidates=refs, default_branch="main",
                index=await _index(repo),
            )

        assert not (parents["alice"] == "bob" and parents["bob"] == "alice")


class TestTheDefaultBranchStaysAParent:
    """Being merged into the default must not cost a branch its parent (D9).

    The rule that a candidate containing you whole cannot be your parent was
    added to stop a FEATURE branch that absorbed you from becoming your parent
    (a merge target is downstream, not upstream). Applied to the default branch
    it backfires: once your work is merged into `main`, main contains you and has
    moved on, so main was excluded — and the inference fell through to an
    unrelated SIBLING.

    Found live: after `keepsgoing` was merged into `master`, its parent became
    `feat/rebase`, and it could read that sibling's knowledge. Merging into the
    default is the ordinary END of a branch, not evidence about where it came
    from.
    """

    async def _parent_after_merge_into_main(self, repo: Path) -> str:
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "sibling")
        _commit_file(repo, "sibling.txt", "sibling work")
        _git(repo, "checkout", "-q", "-b", "mine", "main")
        _commit_file(repo, "mine.txt", "my work")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge mine", "mine")
        _commit_file(repo, "after.txt", "main moves on")

        refs = (await list_branches(repo)).refs
        mine = next(r for r in refs if r.name == "mine")
        parent, _inferred = await infer_parent(
            repo, branch=mine, candidates=refs, default_branch="main",
            index=await _index(repo),
        )
        return parent

    async def test_a_merged_branch_keeps_the_default_as_its_parent(
        self, repo: Path,
    ) -> None:
        assert await self._parent_after_merge_into_main(repo) == "main"

    async def test_it_does_not_adopt_a_sibling(self, repo: Path) -> None:
        """The leak itself: a sibling parent means reading the sibling's
        knowledge, and nothing was ever merged between them."""
        assert await self._parent_after_merge_into_main(repo) != "sibling"

    async def test_a_feature_branch_that_absorbed_you_is_still_refused(
        self, repo: Path,
    ) -> None:
        """The original rule must survive the exception carved out for the
        default branch."""
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "alice")
        _commit_file(repo, "alice.txt", "alice work")
        _git(repo, "checkout", "-q", "-b", "bob", "main")
        _commit_file(repo, "bob.txt", "bob work")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge alice", "alice")

        refs = (await list_branches(repo)).refs
        alice = next(r for r in refs if r.name == "alice")
        parent, _inferred = await infer_parent(
            repo, branch=alice, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent == "main"


class TestAStaleCheckedOutHead:
    """The local head of the CHECKED-OUT branch does not move on fetch (D10).

    `list_branches` preferred a local head over the same-named `origin/*` ref,
    reasoning that a local head is "what a checkout would give you". True for a
    user's own repository; false for the one branch Council has checked out in
    its clone: `git fetch` updates `origin/*` and leaves `refs/heads/<branch>`
    where it was. Only an analysis (which checks out) ever advances it.

    So the default branch's recorded tip went stale, and with it:

    * merges INTO the default branch were invisible to the reachability pass —
      it asked git about an old commit, and nothing was an ancestor of it;
    * the overlay watermark and every `keep`/`rescan` diff measured against a
      commit the branch had long left behind.

    Found live on `git_test` after four e2e runs: it hid behind an analysis,
    which checked out and made the two agree again, so it looked like the forge
    being slow to propagate.

    The rule is not "always prefer the remote" — a local-provider repository is
    a symlink to the user's working tree, where unpushed commits are the truth.
    It is "prefer whichever is not BEHIND the other".
    """

    async def test_the_remote_wins_when_the_local_head_is_behind(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        _commit(repo, "one")
        clone = _clone(repo, tmp_path / "clone")
        # The origin moves; the clone fetches but never checks out.
        _commit(repo, "two")
        _git(clone, "fetch", "-q", "origin")

        branches = {b.name: b.tip_sha for b in (await list_branches(clone)).refs}
        assert branches["main"] == _git(repo, "rev-parse", "HEAD")

    async def test_the_local_head_wins_when_it_is_ahead(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        """A user's own repository with work not yet pushed: the local head is
        the truth, and taking the remote would hide their commits."""
        _commit(repo, "one")
        clone = _clone(repo, tmp_path / "clone")
        _git(clone, "config", "user.email", "t@example.com")
        _git(clone, "config", "user.name", "T")
        _commit_file(clone, "local.txt", "unpushed work")

        branches = {b.name: b.tip_sha for b in (await list_branches(clone)).refs}
        assert branches["main"] == _git(clone, "rev-parse", "HEAD")

    async def test_a_branch_with_only_a_remote_ref_is_unaffected(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        _commit(repo, "one")
        _git(repo, "checkout", "-q", "-b", "feat/remote-only")
        _commit_file(repo, "r.txt", "remote work")
        _git(repo, "checkout", "-q", "main")
        clone = _clone(repo, tmp_path / "clone")

        names = {b.name for b in (await list_branches(clone)).refs}
        assert "feat/remote-only" in names

    async def test_diverged_refs_keep_the_local_one(
        self, repo: Path, tmp_path: Path,
    ) -> None:
        """Neither is behind the other. Preferring the remote would silently
        discard local work; the old rule's instinct was right for this case."""
        _commit(repo, "one")
        clone = _clone(repo, tmp_path / "clone")
        _git(clone, "config", "user.email", "t@example.com")
        _git(clone, "config", "user.name", "T")
        _commit_file(clone, "mine.txt", "local")
        _commit_file(repo, "theirs.txt", "remote")
        _git(clone, "fetch", "-q", "origin")

        branches = {b.name: b.tip_sha for b in (await list_branches(clone)).refs}
        assert branches["main"] == _git(clone, "rev-parse", "HEAD")


@pytest.mark.asyncio
class TestTwoSiblingsCanStillStrandEachOther:
    """The cycle D2 did NOT close, found on real data 2026-08-04.

    ``TestAMergeTargetIsNotAParent`` closes the case where one branch CONTAINS
    the other — the guard keys on exactly that (distance 0 with the candidate
    ahead). Two branches cut from the same commit that then both moved on
    contain nothing of each other, so no guard fires, and each is genuinely the
    other's nearest fork point. The heuristic answers what it was asked; the
    answer is a two-branch cycle that reaches neither the default nor anything
    above it.

    Not hypothetical: recording the shipping inference over the 743 branches of
    ``big-crm`` put 11 branches into four such cycles — ``demo`` and
    ``demo-sso`` (12 and 4 commits past a shared base), ``PROJ-10543`` and
    ``PROJ-10478`` (1 and 1), and two more. Those branches never see the default
    branch's knowledge, which is live now that branch-scoped reads default on.

    Left failing on purpose. The repair belongs where the graph is BUILT — a
    chain that does not terminate at the default is detectable in one pass over
    the inferred parents — not in the pairwise ranking, which answers each
    question correctly in isolation. Weakening the ranking to dodge this is how
    D9 was caused: excluding a candidate to break one cycle sent the inference
    into an unrelated sibling and leaked its knowledge.
    """

    @pytest.mark.xfail(
        reason="BY DESIGN, not unfixed: the ranking answers each pair honestly "
               "and the symmetry is only visible in the assembled map, so the "
               "repair lives one layer up in sync_branches.resolve_parent_cycles "
               "(see tests/unit/test_orchestrator/test_parent_cycles.py). This "
               "case pins that the ranking itself is unchanged — narrowing it "
               "to dodge a cycle is what caused D9.",
        strict=True,
    )
    async def test_two_siblings_do_not_adopt_each_other(self, repo: Path) -> None:
        # The shape measured on big-crm: a shared prefix that is NOT
        # itself a branch, then both siblings move on. Their fork point with
        # each other is therefore NEARER than their fork point with main, which
        # is the whole reason each picks the other.
        _commit(repo, "base")
        _git(repo, "checkout", "-q", "-b", "shared", "main")
        _commit_file(repo, "s1.txt", "shared-1")
        _commit_file(repo, "s2.txt", "shared-2")
        _git(repo, "checkout", "-q", "-b", "demo", "shared")
        for i in range(3):
            _commit_file(repo, f"demo{i}.txt", f"demo-work-{i}")
        _git(repo, "checkout", "-q", "-b", "demo-sso", "shared")
        _commit_file(repo, "sso.txt", "sso-work")
        # The prefix was a scaffold, never a branch anybody has: delete it, or
        # it becomes the obvious parent of both and there is no cycle to find.
        _git(repo, "branch", "-D", "shared")

        refs = (await list_branches(repo)).refs
        parents = {}
        for name in ("demo", "demo-sso"):
            ref = next(r for r in refs if r.name == name)
            parents[name], _ = await infer_parent(
                repo, branch=ref, candidates=refs, default_branch="main",
                index=await _index(repo),
            )

        assert not (
            parents["demo"] == "demo-sso" and parents["demo-sso"] == "demo"
        ), f"two-branch cycle: {parents}"


class TestATreeGitWillNotOwn:
    """A repository git refuses to read is not a repository with no branches.

    The discriminating input is ``GIT_TEST_ASSUME_DIFFERENT_OWNER=1`` — git's own
    knob for the CVE-2022-24765 ownership check, which makes it treat a repository
    the caller owns as foreign. It is the only input on which the broken version
    can answer wrongly: without it every version reads the refs and returns them,
    which is what the control below asserts.

    Measured live 2026-08-27 (AF-379). Council's services run as root; a
    ``local``-provider project's tree is the developer's, uid 1000. git answered
    every read in it with ``fatal: detected dubious ownership`` — on **6 of 6**
    such repositories on the install, while a Council-made clone answered
    normally. The refusal went to stderr, which the runner discarded, so the
    sweep saw an empty ref list and logged "empty repository — it has no commits
    yet" about repositories holding 154 branches. Two projects had their branch
    data frozen for six days behind that sentence.

    Two sibling activities in this repository — ``discover_local_origin`` and
    ``build_local_bundle`` — had already passed ``-c safe.directory=*`` for this
    exact reason, and the workspace image sets it system-wide. This runner is the
    path that missed it.
    """

    async def test_git_reads_a_tree_it_would_otherwise_refuse(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "foreign"
        _init(repo)
        _commit(repo, "one")
        _git(repo, "branch", "feat")
        monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

        report = await list_branches(repo)

        assert {r.name for r in report.refs} == {"main", "feat"}
        assert report.unreadable_reason == ""

    async def test_without_the_knob_the_same_repository_reads_the_same(
        self, tmp_path: Path,
    ) -> None:
        """Positive control: the knob is what makes the case, not the fixture."""
        repo = tmp_path / "ordinary"
        _init(repo)
        _commit(repo, "one")
        _git(repo, "branch", "feat")

        report = await list_branches(repo)

        assert {r.name for r in report.refs} == {"main", "feat"}
        assert report.unreadable_reason == ""

    async def test_a_directory_that_is_not_a_repository_says_so_in_gits_words(
        self, tmp_path: Path,
    ) -> None:
        """The reason travels. Empty refs alone cannot tell this from an empty repo."""
        plain = tmp_path / "plain"
        plain.mkdir()

        report = await list_branches(plain)

        assert report.refs == []
        assert "not a git repository" in report.unreadable_reason.lower()

    async def test_a_repository_with_no_commits_reports_no_reason(
        self, tmp_path: Path,
    ) -> None:
        """The other half of the pair, and the load-bearing one.

        An empty ``unreadable_reason`` MEANS git answered. Without this case the
        reason could be set on every empty result and the two states would
        collapse again — which is the failure being fixed, one layer along.
        """
        empty = tmp_path / "empty"
        _init(empty)

        report = await list_branches(empty)

        assert report.refs == []
        assert report.unreadable_reason == ""


class TestCommitAncestry:
    """``commit_ancestry`` answers in three, because git's ``1`` is not always a verdict.

    Its reader re-admits knowledge whose commit a branch still contains (ADR-167). A "no"
    archives that knowledge, so a "no" git never actually gave — a missing object, a history
    a shallow clone cut off — must not travel as one.
    """

    async def test_a_commit_the_tip_grew_from_is_its_ancestor(self, repo: Path) -> None:
        old = _commit(repo, "one")
        tip = _commit(repo, "two")

        answer = await commit_ancestry(repo, old, tip, shallow=False)

        assert answer.verdict == ANCESTOR
        assert answer.reason == ""

    async def test_the_tip_itself_counts_as_contained(self, repo: Path) -> None:
        """A branch that came back on the very commit an entry was anchored to — measured on
        production for two of fourteen hidden anchors."""
        tip = _commit(repo, "one")

        answer = await commit_ancestry(repo, tip, tip, shallow=False)

        assert answer.verdict == ANCESTOR

    async def test_an_unrelated_line_is_not_an_ancestor(self, repo: Path) -> None:
        """The case ADR-061's incarnation exists for: a name reused for other work."""
        root = _commit(repo, "root")
        _git(repo, "checkout", "-q", "-b", "side")
        other = _commit_file(repo, "side.txt", "other work")
        _git(repo, "checkout", "-q", "main")
        tip = _commit_file(repo, "main.txt", "main work")

        answer = await commit_ancestry(repo, other, tip, shallow=False)

        assert answer.verdict == NOT_ANCESTOR
        assert answer.reason == ""
        # Control: the same instrument answers yes for a commit the tip does contain, so the
        # "no" above is git's answer and not a broken probe.
        assert (await commit_ancestry(repo, root, tip, shallow=False)).verdict == ANCESTOR

    async def test_direction_matters(self, repo: Path) -> None:
        old = _commit(repo, "one")
        tip = _commit(repo, "two")

        answer = await commit_ancestry(repo, tip, old, shallow=False)

        assert answer.verdict == NOT_ANCESTOR

    async def test_a_commit_the_clone_does_not_have_is_unknown_and_says_why(
        self, repo: Path,
    ) -> None:
        tip = _commit(repo, "one")

        answer = await commit_ancestry(repo, "f" * 40, tip, shallow=False)

        assert answer.verdict == ANCESTRY_UNKNOWN
        assert answer.reason, "the cause must travel, not a bare unknown"

    async def test_no_commit_to_compare_is_unknown(self, repo: Path) -> None:
        tip = _commit(repo, "one")

        assert (await commit_ancestry(repo, "", tip, shallow=False)).verdict == ANCESTRY_UNKNOWN
        assert (await commit_ancestry(repo, tip, "", shallow=False)).verdict == ANCESTRY_UNKNOWN

    async def test_a_shallow_clones_no_is_not_a_verdict(self, tmp_path: Path) -> None:
        """Both tips are present, but the history joining them was never fetched.

        git answers 1 here exactly as it does for unrelated lines, so the clone cannot tell
        "not contained" from "I do not have the path". Treating it as a verdict would archive
        knowledge on a question git could not answer.
        """
        src = tmp_path / "src"
        _init(src)
        _commit(src, "root")
        _git(src, "checkout", "-q", "-b", "side")
        side_tip = _commit_file(src, "side.txt", "side")
        _git(src, "checkout", "-q", "main")
        main_tip = _commit_file(src, "main.txt", "main")
        shallow = tmp_path / "shallow"
        subprocess.run(  # noqa: S603
            ["git", "clone", "-q", "--depth", "1", "--no-single-branch",  # noqa: S607
             f"file://{src}", str(shallow)],
            check=True, capture_output=True,
        )

        answer = await commit_ancestry(shallow, side_tip, main_tip, shallow=True)

        assert answer.verdict == ANCESTRY_UNKNOWN
        assert "shallow" in answer.reason
        # Control: the same question in the full history is a genuine "no" — the shallow
        # flag is what changes the answer, not the commits.
        assert (
            await commit_ancestry(src, side_tip, main_tip, shallow=False)
        ).verdict == NOT_ANCESTOR
        # And a positive is still provable in the shallow clone.
        assert (
            await commit_ancestry(shallow, main_tip, main_tip, shallow=True)
        ).verdict == ANCESTOR


class TestDeletionsToDefer:
    """ONE rule for which unseen branches nobody may call gone yet (ADR-167).

    graph-service marks deleted only what this leaves, and the sweep's vanished-branch rescue asks
    git only about the same set — two copies of the rule would let the two sides disagree about
    which branch vanished.
    """

    def test_without_a_mirror_record_every_unseen_branch_waits(self) -> None:
        assert deletions_to_defer(
            {"feat/a", "feat/b"}, unmirrored=[], deletions_deferred="no record yet",
        ) == {"feat/a", "feat/b"}

    def test_with_a_record_only_the_heads_it_has_not_fetched_wait(self) -> None:
        # feat/gone is absent from the clone AND from the forge's list: really gone.
        assert deletions_to_defer(
            {"feat/unfetched", "feat/gone"}, unmirrored=["feat/unfetched", "feat/present"],
            deletions_deferred="",
        ) == {"feat/unfetched"}

    def test_a_head_the_clone_shows_is_never_deferred(self) -> None:
        # Unmirrored at the record's time, fetched since: it is reported, so it is not unseen.
        assert deletions_to_defer(set(), unmirrored=["feat/x"], deletions_deferred="") == set()

    def test_nothing_unseen_defers_nothing(self) -> None:
        assert deletions_to_defer([], unmirrored=[], deletions_deferred="no record yet") == set()


class TestMergeRequestLinesWaitForTheirOwnMirror:
    """A merge request's line leaves the clone only by the MERGE-REQUEST mirror's word (ADR-181).

    The branch mirror's record says nothing about ``refs/council/merge-requests/``: a clone made
    since the last merge-request pass holds no merge-request line at all, and reading that as
    "every open merge request from a fork was closed" would archive their knowledge and bring them
    back next pass under a new incarnation — the ADR-167 failure, one namespace over.
    """

    def test_unvouched_merge_request_lines_wait_and_branches_do_not(self) -> None:
        assert deletions_to_defer(
            {"pull/7", "feat/gone"},
            unmirrored=[],
            deletions_deferred="",
            merge_request_lines={"pull/7", "pull/8"},
            merge_request_lines_unvouched="the merge-request mirror has not listed this clone yet",
        ) == {"pull/7"}

    def test_vouched_merge_request_lines_are_judged_like_any_line(self) -> None:
        # The mirror listed the forge and removed pull/7: the merge request is closed.
        assert deletions_to_defer(
            {"pull/7"},
            unmirrored=["pull/9"],
            deletions_deferred="",
            merge_request_lines={"pull/7"},
            merge_request_lines_unvouched="",
        ) == set()

    def test_a_merge_request_head_not_fetched_yet_waits_like_a_branch_head(self) -> None:
        assert deletions_to_defer(
            {"pull/9"},
            unmirrored=["pull/9"],
            deletions_deferred="",
            merge_request_lines={"pull/9"},
            merge_request_lines_unvouched="",
        ) == {"pull/9"}

    def test_the_branch_mirrors_silence_still_holds_every_line(self) -> None:
        assert deletions_to_defer(
            {"pull/7", "feat/a"},
            unmirrored=[],
            deletions_deferred="no record yet",
            merge_request_lines={"pull/7"},
            merge_request_lines_unvouched="",
        ) == {"pull/7", "feat/a"}
