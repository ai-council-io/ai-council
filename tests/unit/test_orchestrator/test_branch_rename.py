"""Renaming a branch must not archive its knowledge (D14).

Neither GitLab nor GitHub has a rename: it is push-the-new-name plus
delete-the-old, and both halves usually land in one action. To Council that looks
exactly like an abandoned branch, so ADR-061 §12 archives everything written on
it — while the work continues, unchanged, under the new name.

Live on ``git_test`` (2026-08-02, seventh run): ``feat/rename-old`` became
``feat/rename-new`` at the identical tip, and the entry written before the rename
was visible to nobody afterwards. Not the new branch, not master, not the author.

The evidence is unambiguous and already in hand: a branch vanished, and a live
branch stands on the SAME tip SHA. Whether a human calls that a rename or a fresh
branch cut at that exact commit does not matter — both readings want the same
answer, because a branch cut at that commit inherits everything visible there
anyway.

Two limits are deliberate:

* **The default branch is never the beneficiary.** Its tip coincides with every
  branch that was pushed before its first commit, and D12 is the record of what
  publishing to master costs. The price is that a fast-forward merge into the
  default followed by deleting the source is still not seen here — that shape
  goes through a merge request, which the forge pass reads.
* **Equal tips only.** Anything looser is the fuzzy content test that
  ``content_merged_into`` refuses to be, for the same reason.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.branch_witness import BranchHistory

from tests.unit.test_orchestrator.vanished_pass_fakes import equivalent, holding


def _ref(name: str, sha: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=sha)


async def _specs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    seen: list[BranchRef],
    known: dict[str, str],
    parents: dict[str, str] | None = None,
) -> list[tuple[str, str, str]]:
    async def _none(
        _repo: Path, *, target: BranchRef, candidates: list[BranchRef],
    ) -> list[str]:
        """Git answers nothing: a rename leaves no ancestry to find beyond the
        identity this pass is about, and no patch-id difference either."""
        return []

    monkeypatch.setattr(mod, "tips_containing", holding(None))
    monkeypatch.setattr(mod, "content_merged_into", equivalent(None))
    monkeypatch.setattr(mod, "content_contained_in", _none)
    specs = await mod._merges_from_vanished(  # noqa: SLF001
        Path("/nowhere"),
        seen=seen,
        known_tips=known,
        parent_of=parents or {},
        default_branch="master",
        history=BranchHistory(trunks={r.name: {r.tip_sha} for r in seen}),
    )
    return [(s.source, s.target, s.kind) for s in specs]


MASTER = _ref("master", "sha-master")


@pytest.mark.asyncio
class TestARenamedBranch:
    async def test_its_knowledge_follows_the_new_name(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The live case, in one action."""
        specs = await _specs(
            monkeypatch,
            seen=[MASTER, _ref("feat/new", "sha-work")],
            known={"master": "sha-master", "feat/old": "sha-work"},
        )

        assert specs == [("feat/old", "feat/new", "merge")]

    async def test_it_works_when_the_new_name_was_pushed_first(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Push the new name, delete the old one later — two sweeps apart. The
        new branch is no longer new by then, so the rule cannot lean on that."""
        specs = await _specs(
            monkeypatch,
            seen=[MASTER, _ref("feat/new", "sha-work")],
            known={
                "master": "sha-master",
                "feat/new": "sha-work",
                "feat/old": "sha-work",
            },
        )

        assert specs == [("feat/old", "feat/new", "merge")]

    async def test_a_branch_that_merely_moved_on_is_not_a_rename(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Equal tips is the whole evidence. A branch whose tip is close but not
        identical proves nothing, and guessing there is how a leak starts."""
        specs = await _specs(
            monkeypatch,
            seen=[MASTER, _ref("feat/new", "sha-other")],
            known={"master": "sha-master", "feat/old": "sha-work"},
        )

        assert specs == []


@pytest.mark.asyncio
class TestTheDefaultBranchIsNeverTheBeneficiary:
    async def test_a_deleted_empty_branch_does_not_publish_to_the_default(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A branch pushed before its first commit stands on master's tip. §12
        archives it when it is deleted unmerged, and D12 is the record of what
        the other answer costs."""
        specs = await _specs(
            monkeypatch,
            seen=[MASTER],
            known={"master": "sha-master", "feat/empty": "sha-master"},
        )

        assert specs == []

    async def test_a_sibling_at_the_same_tip_still_benefits(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Only the DEFAULT is excluded — a feature branch standing exactly
        where the deleted one stood is the rename case by another name."""
        specs = await _specs(
            monkeypatch,
            seen=[MASTER, _ref("feat/twin", "sha-master")],
            known={"master": "sha-master", "feat/empty": "sha-master"},
        )

        assert specs == [("feat/empty", "feat/twin", "merge")]
