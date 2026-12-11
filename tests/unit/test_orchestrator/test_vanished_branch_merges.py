"""A branch that vanished may still have been merged (E2E third run, D6 rest).

The fix that preceded this one taught the content pass to ask about a branch's
PARENT, not only the default. It closed the case where a sweep lands between the
squashed push and the deletion — and only that case, because content can only be
compared while the branch is still in the clone.

GitLab's "Squash and merge" + "Delete source branch" is ONE action, so the common
case arrives with the branch already gone: the sweep sees it missing, finds no
`MERGED_INTO` edge, and ADR-061 §12 archives its knowledge although the work is
sitting in the target.

The missing ingredient is not information — Council recorded the branch's tip SHA
on its own `:Branch` node — it is that nothing looked. `git` can still answer for
a commit whose ref is gone: `--prune` removes refs, not objects, and the object
survives until `git gc`. When it has already been collected, git simply fails and
the branch is archived as before: this can only ever rescue a merge, never invent
one.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod

from tests.unit.test_orchestrator.vanished_pass_fakes import equivalent, holding


def _ref(name: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=f"tip-{name}")


SEEN = [_ref("master"), _ref("feat/mid")]
KNOWN = {"master": "tip-master", "feat/mid": "tip-feat/mid",
         "feat/leaf": "tip-feat/leaf"}
PARENTS = {"feat/mid": "master", "feat/leaf": "feat/mid"}


async def _merges(
    monkeypatch: pytest.MonkeyPatch,
    contained: dict[str, list[str]],
    known: dict[str, str] | None = None,
) -> set[tuple[str, str]]:
    async def _nothing(
        _repo: Path, *, target: BranchRef, candidates: list[BranchRef],
    ) -> list[str]:
        """Tree containment is D16's subject, tested on its own helper."""
        return []

    # A squash leaves no ancestry — that is what makes it a squash.
    monkeypatch.setattr(mod, "tips_containing", holding(None))
    monkeypatch.setattr(mod, "content_contained_in", _nothing)
    monkeypatch.setattr(mod, "content_merged_into", equivalent(contained))
    specs = await mod._merges_from_vanished(  # noqa: SLF001
        Path("/nowhere"),
        seen=SEEN,
        known_tips=KNOWN if known is None else known,
        parent_of=PARENTS,
        default_branch="master",
    )
    return {(s.source, s.target) for s in specs}


@pytest.mark.asyncio
class TestAVanishedBranch:
    async def test_a_squash_into_its_parent_is_still_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The live case: leaf squashed into mid and deleted in one action."""
        found = await _merges(monkeypatch, {"feat/mid": ["feat/leaf"]})

        assert found == {("feat/leaf", "feat/mid")}

    async def test_a_squash_into_the_default_is_found_too(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _merges(monkeypatch, {"master": ["feat/leaf"]})

        assert found == {("feat/leaf", "master")}

    async def test_a_branch_still_present_is_not_reconsidered(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Only the vanished are asked about here; the ordinary passes already
        cover everything git can still see, and re-asking would double-report."""
        found = await _merges(monkeypatch, {"master": ["feat/mid"]})

        assert found == set()

    async def test_a_vanished_branch_that_was_not_merged_stays_unmerged(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Abandoned work must still be archived — that is what §12 is for."""
        found = await _merges(monkeypatch, {})

        assert found == set()

    async def test_a_branch_with_no_recorded_tip_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Nothing to ask git about; guessing would be worse than archiving."""
        found = await _merges(
            monkeypatch,
            {"feat/mid": ["feat/leaf"]},
            known={"master": "tip-master", "feat/mid": "t", "feat/leaf": ""},
        )

        assert found == set()

    async def test_the_merge_is_recorded_as_a_squash(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Equivalent content, different commits — that is what the evidence
        supports, and the anchor repair keys off the kind (ADR-061 §8)."""

        async def _nothing(
            _repo: Path, *, target: BranchRef, candidates: list[BranchRef],
        ) -> list[str]:
            return []

        monkeypatch.setattr(mod, "tips_containing", holding(None))
        monkeypatch.setattr(mod, "content_contained_in", _nothing)
        monkeypatch.setattr(
            mod, "content_merged_into", equivalent({"feat/mid": ["feat/leaf"]}),
        )
        specs = await mod._merges_from_vanished(  # noqa: SLF001
            Path("/nowhere"), seen=SEEN, known_tips=KNOWN,
            parent_of=PARENTS, default_branch="master",
        )

        assert [s.kind for s in specs] == ["squash"]


@pytest.mark.asyncio
class TestTheRescueIsRetryable:
    """A branch already marked ``deleted`` must still be rescuable.

    Excluding deleted branches from the known set made the rescue one-shot: a
    sweep landing between the deletion and the target's push marks the branch
    deleted, and it then becomes invisible to this pass forever — however
    plainly git can still prove the merge. Observed exactly that way live.
    """

    async def test_a_branch_marked_deleted_is_still_asked_about(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _merges(monkeypatch, {"master": ["feat/leaf"]})

        assert found == {("feat/leaf", "master")}
