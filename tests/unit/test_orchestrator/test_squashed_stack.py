"""A squash of SEVERAL commits must be seen — and only that (D16, D17).

``content_merged_into`` compares patch-ids, and its own docstring names what that
cannot do: "a squash of SEVERAL commits into one — the combined patch has a
different patch-id from every original". The gap was called narrow for seven
runs. It is not: patch-id equivalence only ever rescues a branch with ONE commit,
and most branches have more, so squash-merge plus delete lost knowledge for the
majority of real branches.

Measured live (eighth run): a three-level stack, two commits per level, squashed
upward and deleted in one action. Every level archived, every entry gone, all six
commits reported missing by ``git cherry`` — while master's tree held the work.

**The first fix asked the wrong question and leaked (D17, ninth run).** It
accepted a diff made only of ADDED paths, reasoning that the target may have
gained work since. A branch whose work is DELETING files diffs against the target
exactly that way: the files it removed are still in the target, so they read as
additions. An abandoned deletion branch was therefore published to everyone
instead of being archived — the worst direction there is, introduced by the fix
for the previous run's finding.

The question that cannot make that mistake is asked about the branch's OWN work:
the paths it touched since the merge-base must be paths where it no longer
disagrees with the target. Those are exactly the paths a deletion branch still
disagrees on.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.content_merges import content_contained_in
from ai_council_shared.git_branches.refs import BranchRef

from tests.git_branches_modules import patch_everywhere


class _Git:
    """Answers the three questions the helper asks."""

    def __init__(
        self,
        *,
        base: str = "sha-base",
        touched: str = "",
        differing: str = "",
    ) -> None:
        self.base = base
        self.touched = touched
        self.differing = differing

    async def __call__(self, _repo: Path, *args: str) -> tuple[int, str, str]:
        # The third element is git's stderr: the runner returns it so a caller
        # can say WHY it got nothing, rather than leaving an empty answer that
        # reads as "there is nothing here" (AF-379).
        if args[0] == "merge-base":
            return (0, self.base, "") if self.base else (128, "", "no merge base")
        if args[0] == "diff":
            # ``diff --name-only <base> <tip>`` vs ``<tip> <target>``
            return (
                (0, self.touched, "") if args[2] == "sha-base"
                else (0, self.differing, "")
            )
        raise AssertionError(args)


def _ref(name: str, sha: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=sha)


TARGET = _ref("master", "sha-master")
BRANCH = _ref("s8/c", "sha-c")


async def _contained(monkeypatch: pytest.MonkeyPatch, git: _Git) -> list[str]:
    patch_everywhere(monkeypatch, "run_git", git)
    return await content_contained_in(
        Path("/nowhere"), target=TARGET, candidates=[BRANCH],
    )


@pytest.mark.asyncio
class TestAStackSquashedIntoTheDefault:
    async def test_the_branch_is_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The live case: master holds this branch's files and more besides."""
        git = _Git(touched="c1.md\nc2.md\n", differing="later.md\n")

        assert await _contained(monkeypatch, git) == ["s8/c"]

    async def test_an_identical_tree_counts_as_present(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The target took the work and nothing else happened since."""
        git = _Git(touched="c1.md\n", differing="")

        assert await _contained(monkeypatch, git) == ["s8/c"]


@pytest.mark.asyncio
class TestWhatMustNeverBeCalledMerged:
    async def test_a_branch_whose_work_is_deleting_files(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """D17, reproduced live: the removed files are still in the target, so
        the old rule read them as additions and published an abandoned branch."""
        git = _Git(touched="a1.md\nb1.md\n", differing="a1.md\nb1.md\n")

        assert await _contained(monkeypatch, git) == []

    async def test_a_branch_with_no_work_of_its_own(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Nothing touched since the merge-base. D12's empty branch by another
        road, and there is no work to declare landed."""
        git = _Git(touched="", differing="later.md\n")

        assert await _contained(monkeypatch, git) == []

    async def test_work_the_target_modified(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A reverted merge: the path is there, the content is not."""
        git = _Git(touched="c1.md\n", differing="c1.md\nother.md\n")

        assert await _contained(monkeypatch, git) == []

    async def test_work_the_target_took_only_part_of(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A partial cherry-pick: one of three paths landed."""
        git = _Git(touched="p1.md\np2.md\np3.md\n", differing="p2.md\np3.md\n")

        assert await _contained(monkeypatch, git) == []

    async def test_a_path_the_target_renamed(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Same bytes at another path. Conservative: the branch's work as the
        branch left it is not what the target has."""
        git = _Git(touched="c1.md\n", differing="c1.md\nmoved.md\n")

        assert await _contained(monkeypatch, git) == []

    async def test_unrelated_histories_are_skipped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No merge-base, no question to ask — and no guessing."""
        assert await _contained(monkeypatch, _Git(base="")) == []

    async def test_a_candidate_without_a_tip_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        patch_everywhere(monkeypatch, "run_git", _Git())
        found = await content_contained_in(
            Path("/nowhere"), target=TARGET, candidates=[_ref("s8/x", "")],
        )

        assert found == []

    async def test_the_target_is_never_its_own_source(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        patch_everywhere(monkeypatch, "run_git", _Git())
        found = await content_contained_in(
            Path("/nowhere"), target=TARGET, candidates=[TARGET],
        )

        assert found == []
