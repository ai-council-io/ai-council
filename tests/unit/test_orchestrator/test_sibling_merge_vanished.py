"""A vanished branch may have been merged into a SIBLING (D13).

The vanished-branch rescue asks about two targets: the branch's recorded parent
and the repository's default. That is the right economy for the CONTENT question
— ``git cherry`` computes patch-ids over history, so all-against-all is genuinely
expensive — and it is the wrong economy for the ancestry question, which answers
exactly and, since ADR-168, costs one ``for-each-ref --contains`` for every live
branch at once (``tips_containing``).

Live on ``git_test`` (2026-08-02, seventh run): ``feat/sib-a`` was merged into
``feat/sib-b`` — a sibling, neither its parent nor the default — and deleted in
the same action. Nobody asked ``feat/sib-b``, so the branch was archived and its
entry vanished from every reader, including the branch that had just absorbed the
work. Merging a task branch into a colleague's feature branch is ordinary.

So ancestry is now asked of EVERY live branch, and content stays where it was.

The topology guard travels with it. Without it this pass would re-open D12 from
the other side: a branch cut FROM the vanished one also has its tip as an
ancestor, and calling that a merge would publish a deleted branch's knowledge to
work that merely descends from it. One rule — a commit the target grew out of
lies on its first-parent chain — used by both passes.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.branch_witness import BranchHistory

from tests.unit.test_orchestrator.vanished_pass_fakes import equivalent, holding


def _ref(name: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=f"tip-{name}")


SEEN = [_ref("master"), _ref("feat/sib-b"), _ref("feat/other")]
KNOWN = {
    "master": "tip-master",
    "feat/sib-b": "tip-feat/sib-b",
    "feat/other": "tip-feat/other",
    "feat/sib-a": "tip-feat/sib-a",
}
PARENTS = {"feat/sib-b": "master", "feat/sib-a": "master"}


async def _specs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ancestor_of: dict[str, list[str]] | None = None,
    equivalent_in: dict[str, list[str]] | None = None,
    trunks: dict[str, set[str]] | None = None,
) -> list[tuple[str, str, str]]:
    def _answer(table: dict[str, list[str]] | None):
        async def _fn(
            _repo: Path, *, target: BranchRef, candidates: list[BranchRef],
        ) -> list[str]:
            names = {c.name for c in candidates}
            return [n for n in (table or {}).get(target.name, []) if n in names]

        return _fn

    monkeypatch.setattr(mod, "tips_containing", holding(ancestor_of))
    monkeypatch.setattr(mod, "content_merged_into", equivalent(equivalent_in))
    monkeypatch.setattr(mod, "content_contained_in", _answer(None))
    specs = await mod._merges_from_vanished(  # noqa: SLF001
        Path("/nowhere"),
        seen=SEEN,
        known_tips=KNOWN,
        parent_of=PARENTS,
        default_branch="master",
        history=BranchHistory(trunks=trunks or {}),
    )
    return [(s.source, s.target, s.kind) for s in specs]


@pytest.mark.asyncio
class TestAMergeIntoASibling:
    async def test_it_is_rescued(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The live case: neither the parent nor the default absorbed it."""
        specs = await _specs(
            monkeypatch, ancestor_of={"feat/sib-b": ["feat/sib-a"]},
        )

        assert specs == [("feat/sib-a", "feat/sib-b", "merge")]

    async def test_every_target_it_reached_is_recorded(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A branch merged in two places must reach the readers of both. The
        pass used to stop at the first target it found, which made the answer
        depend on the order the targets happened to be listed in."""
        specs = await _specs(
            monkeypatch,
            ancestor_of={
                "feat/sib-b": ["feat/sib-a"], "feat/other": ["feat/sib-a"],
            },
        )

        assert sorted(s[1] for s in specs) == ["feat/other", "feat/sib-b"]


@pytest.mark.asyncio
class TestTheTopologyGuardTravelsWithIt:
    async def test_descent_from_the_vanished_branch_is_not_a_merge(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``feat/other`` was cut FROM the deleted branch, so its tip is an
        ancestor by descent. Calling that a merge is D12 from the other side."""
        specs = await _specs(
            monkeypatch,
            ancestor_of={"feat/other": ["feat/sib-a"]},
            trunks={"feat/other": {"tip-feat/sib-a", "tip-master"}},
        )

        assert specs == []

    async def test_a_real_merge_beside_a_descendant_still_lands(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        specs = await _specs(
            monkeypatch,
            ancestor_of={
                "feat/other": ["feat/sib-a"], "feat/sib-b": ["feat/sib-a"],
            },
            trunks={"feat/other": {"tip-feat/sib-a"}},
        )

        assert specs == [("feat/sib-a", "feat/sib-b", "merge")]


@pytest.mark.asyncio
class TestWhatMustNotChange:
    async def test_content_is_still_asked_only_of_parent_and_default(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``git cherry`` is the expensive question; widening it to every branch
        is the quadratic cost the pass was written to avoid."""
        asked: list[str] = []

        async def _no_ancestry(
            _repo: Path, *, target: BranchRef, candidates: list[BranchRef],
        ) -> list[str]:
            return []

        monkeypatch.setattr(mod, "tips_containing", holding(None))
        monkeypatch.setattr(mod, "content_merged_into", equivalent(None, asked=asked))
        monkeypatch.setattr(mod, "content_contained_in", _no_ancestry)
        await mod._merges_from_vanished(  # noqa: SLF001
            Path("/nowhere"), seen=SEEN, known_tips=KNOWN, parent_of=PARENTS,
            default_branch="master", history=BranchHistory(),
        )

        assert "feat/other" not in asked

    async def test_a_squash_into_the_parent_still_works(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        specs = await _specs(
            monkeypatch, equivalent_in={"master": ["feat/sib-a"]},
        )

        assert specs == [("feat/sib-a", "master", "squash")]

    async def test_nothing_found_means_nothing_recorded(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert await _specs(monkeypatch) == []


@pytest.mark.asyncio
class TestABranchAlreadyResolvedIsLeftAlone:
    """Widening ancestry to every branch made an old merge noisy (same run).

    ``feat/child`` had been merged into master and deleted a run earlier. Its
    commits are therefore in master, and every branch cut from master afterwards
    contains them — reached through the merge commit's SECOND parent, so the
    first-parent guard rightly does not call it descent. The rescue then recorded
    it as merged into eight unrelated branches, and would do so again on every
    sweep.

    The rescue exists for a merge NOBODY recorded. A branch already marked
    ``merged`` has one, so asking again can only add noise to the screen a human
    reads to check Council against the repository.

    ``deleted`` branches must still be asked — that is the D6 lesson and the
    reason they stay in the known set at all.
    """

    async def test_a_merged_branch_is_not_asked_about_again(self) -> None:
        rows = [
            {"repo_id": "r", "name": "feat/old", "tip_sha": "t1",
             "status": "merged", "parent": "master"},
        ]

        assert mod._vanishable(rows, "r") == mod.KnownBranches()  # noqa: SLF001

    async def test_a_deleted_branch_is_still_asked_about(self) -> None:
        rows = [
            {"repo_id": "r", "name": "feat/gone", "tip_sha": "t2",
             "status": "deleted", "parent": "master"},
        ]

        known = mod._vanishable(rows, "r")  # noqa: SLF001

        assert known.tips == {"feat/gone": "t2"}
        assert known.parents == {"feat/gone": "master"}

    async def test_another_repository_is_never_mixed_in(self) -> None:
        rows = [
            {"repo_id": "other", "name": "feat/gone", "tip_sha": "t3",
             "status": "active", "parent": "master"},
        ]

        assert mod._vanishable(rows, "r") == mod.KnownBranches()  # noqa: SLF001


@pytest.mark.asyncio
class TestWorkAlreadyInTheDefault:
    """D15's rule must reach this pass too (tenth run).

    A branch merged into the default and deleted in ONE action is resolved by
    this pass, not by the reachability one — and it arrives in every branch cut
    from the default afterwards through the merge commit's SECOND parent, which
    the trunk guard cannot see. Live: ``feat/dual`` was merged into master and
    deleted, and came out merged into ``task/42`` as well, a branch created
    after it and by nobody's doing.

    Excluding ``merged`` branches from the known set (D13's own regression fix)
    cannot help here: the branch is being resolved for the first time in this
    very sweep, so nothing has marked it merged yet.

    Same rule, same reason: work already in the default reaches everything
    descending from it by inheritance. The default itself stays exempt — that is
    where the merge landed.
    """

    async def _specs_with_default(
        self, monkeypatch: pytest.MonkeyPatch, ancestor_of: dict[str, list[str]],
    ) -> list[tuple[str, str]]:
        specs = await _specs(monkeypatch, ancestor_of=ancestor_of)
        return [(s[0], s[1]) for s in specs]

    async def test_it_is_not_merged_into_a_branch_cut_afterwards(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await self._specs_with_default(
            monkeypatch,
            {"master": ["feat/sib-a"], "feat/sib-b": ["feat/sib-a"],
             "feat/other": ["feat/sib-a"]},
        )

        assert found == [("feat/sib-a", "master")]

    async def test_a_merge_into_a_sibling_still_lands(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """D13 must not regress: work NOT in the default reached the sibling one
        way only."""
        found = await self._specs_with_default(
            monkeypatch, {"feat/sib-b": ["feat/sib-a"]},
        )

        assert found == [("feat/sib-a", "feat/sib-b")]
