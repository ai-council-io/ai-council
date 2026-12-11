"""A vanished branch merged ORDINARILY must be rescued too (E2E sixth run, D11).

``_merges_from_vanished`` was built for GitLab's "Squash and merge" + "Delete
source branch", so it asked git exactly one question — ``git cherry``, patch-id
equivalence. That question is the right one for a squash and the WRONG one for a
plain merge, and the reason is stated in ``content_merged_into`` itself:

    An empty answer means the branch has no commits the target lacks by
    ancestry either — plain reachability already covers that case.

True for ``_merges_from_content``, which only ever runs over branches git can
still see. False here: the branch is gone, so no reachability pass runs for it
and nothing covers the case. ``git cherry`` prints nothing when every commit is
literally in the target, the helper reads that as "not merged", and the branch is
archived by §12.

The shape this loses is the commonest one there is — "Merge pull request" plus
"Delete branch" on GitHub, "Merge" plus "Delete source branch" on GitLab.

Reproduced live on ``git_test``: ``feat/child`` was merged into ``master`` with a
real ``--no-ff`` commit and deleted. Git in Council's own clone answered plainly
— the object was present, ``merge-base --is-ancestor`` said YES — and the branch
was still marked ``deleted`` with both of its entries lost to master.

So the rescue must ask BOTH questions git can answer about a dead tip:
ancestry first (stronger evidence, and it names the merge for what it was), then
content. Neither can invent a merge: an object that has been collected fails both.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import MergeSpec
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod

from tests.unit.test_orchestrator.vanished_pass_fakes import equivalent, holding


def _ref(name: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=f"tip-{name}")


SEEN = [_ref("master"), _ref("feat/mid")]
KNOWN = {"master": "tip-master", "feat/mid": "tip-feat/mid",
         "feat/leaf": "tip-feat/leaf"}
PARENTS = {"feat/mid": "master", "feat/leaf": "feat/mid"}


async def _specs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ancestor_of: dict[str, list[str]] | None = None,
    equivalent_in: dict[str, list[str]] | None = None,
) -> list[MergeSpec]:
    """Run the pass with git's two answers stubbed independently."""

    def _answer(
        table: dict[str, list[str]] | None,
    ) -> Callable[..., Awaitable[list[str]]]:
        async def _fn(
            _repo: Path, *, target: BranchRef, candidates: list[BranchRef],
        ) -> list[str]:
            names = {c.name for c in candidates}
            return [n for n in (table or {}).get(target.name, []) if n in names]

        return _fn

    monkeypatch.setattr(mod, "tips_containing", holding(ancestor_of))
    monkeypatch.setattr(mod, "content_merged_into", equivalent(equivalent_in))
    monkeypatch.setattr(mod, "content_contained_in", _answer(None))
    return await mod._merges_from_vanished(  # noqa: SLF001
        Path("/nowhere"),
        seen=SEEN,
        known_tips=KNOWN,
        parent_of=PARENTS,
        default_branch="master",
    )


@pytest.mark.asyncio
class TestAnOrdinaryMergeThenDelete:
    async def test_it_is_rescued(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The live case: merged with a merge commit, deleted in one action."""
        specs = await _specs(monkeypatch, ancestor_of={"master": ["feat/leaf"]})

        assert [(s.source, s.target) for s in specs] == [("feat/leaf", "master")]

    async def test_it_is_recorded_as_a_merge_not_a_squash(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The kind is evidence, not decoration: the anchor repair keys off it
        (ADR-061 §8), and a squash needs work an ordinary merge does not."""
        specs = await _specs(monkeypatch, ancestor_of={"master": ["feat/leaf"]})

        assert [s.kind for s in specs] == ["merge"]

    async def test_a_merge_into_the_parent_is_rescued_too(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        specs = await _specs(monkeypatch, ancestor_of={"feat/mid": ["feat/leaf"]})

        assert [(s.source, s.target) for s in specs] == [("feat/leaf", "feat/mid")]


@pytest.mark.asyncio
class TestTheSquashRescueStillWorks:
    async def test_content_equivalence_is_still_asked(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Ancestry says no for a squash — the commits were replaced — so the
        pass must not stop at the first question."""
        specs = await _specs(monkeypatch, equivalent_in={"master": ["feat/leaf"]})

        assert [(s.source, s.target, s.kind) for s in specs] == [
            ("feat/leaf", "master", "squash"),
        ]

    async def test_neither_answer_means_the_branch_stays_unmerged(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Abandoned work must still be archived — that is what §12 is for, and
        a collected object fails both questions exactly this way."""
        specs = await _specs(monkeypatch)

        assert specs == []

    async def test_one_edge_when_both_answers_agree(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A fast-forward satisfies both. The stronger answer names it."""
        specs = await _specs(
            monkeypatch,
            ancestor_of={"master": ["feat/leaf"]},
            equivalent_in={"master": ["feat/leaf"]},
        )

        assert [(s.target, s.kind) for s in specs] == [("master", "merge")]
