"""Descent must be told from a merge by TOPOLOGY, not by a name (D12).

``_merges_from_git`` reads merges out of reachability, which cannot tell "the
source was merged into the target" from "the target descends from the source" —
both make the source's tip an ancestor. The old guard papered over that with a
name: drop the edge when the source IS the default branch. That covers the one
shape it was written for and nothing else.

Found live on ``git_test`` (2026-08-02, seventh run) within one sweep of creating
it: ``feat/empty``, pushed straight after branching with no commits of its own,
sits on master's tip — so its tip is an ancestor of EVERY branch. The sweep wrote
eight ``MERGED_INTO`` edges out of it, and the entry written on ``feat/empty``
became visible on master and on seven unrelated feature branches.

That is the failure direction ADR-061 names as the worst one, and the reason
``content_merged_into`` is deliberately strict: inventing a merge publishes a
feature branch's knowledge to everyone. Pushing a branch before the first commit
is not exotic — ``git push -u`` right after branching does it, and so does every
task stand Council creates.

The fact the guard should have rested on is in the commit graph: a commit the
target DESCENDS from lies on the target's **first-parent chain**, while a commit
a merge brought in is reachable only through a merge commit's second parent. So
the rule becomes topological, and it subsumes the name guard — the default's tip
is on the first-parent chain of every branch cut from it.

What this deliberately does NOT try to tell apart: a fast-forward merge leaves
the two branches on the SAME commit, which is exactly what a freshly-cut branch
looks like. Git records no order of events, so the ambiguity is real rather than
a gap in the rule — and the vanished-branch rescue still catches the usual shape
(fast-forward, then delete the source) by ancestry.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod


def _ref(name: str, sha: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=sha)


# master ── o1 (feat/oct-1)
#   └─ feat/empty, pushed with no commits, so it points AT master's tip.
MASTER = _ref("master", "sha-master")
EMPTY = _ref("feat/empty", "sha-master")
OCT = _ref("feat/oct-1", "sha-o1")
REFS = [MASTER, EMPTY, OCT]

# Every branch here was cut from master, so master's tip is on each one's
# first-parent chain; nothing was ever merged.
CHAINS = {
    "sha-master": {"sha-master"},
    "sha-o1": {"sha-o1", "sha-master"},
}


async def _merges(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reachable: dict[str, list[str]],
    chains: dict[str, set[str]] | None = None,
    refs: list[BranchRef] | None = None,
) -> set[tuple[str, str]]:
    async def _merged_into(
        _repo: Path, *, target: BranchRef, candidates: list[str],
    ) -> list[str]:
        return [c for c in reachable.get(target.name, []) if c in candidates]

    async def _first_parent_shas(_repo: Path, tip: str) -> set[str]:
        return (CHAINS if chains is None else chains).get(tip, set())

    monkeypatch.setattr(mod, "merged_into", _merged_into)
    monkeypatch.setattr(mod, "first_parent_shas", _first_parent_shas)
    specs = await mod._merges_from_git(  # noqa: SLF001
        Path("/nowhere"), REFS if refs is None else refs, "master",
    )
    return {(s.source, s.target) for s in specs}


@pytest.mark.asyncio
class TestABranchWithNoCommitsOfItsOwn:
    async def test_it_is_not_merged_into_the_default(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The live leak: its entry became visible on master."""
        found = await _merges(
            monkeypatch, reachable={"master": ["feat/empty"]},
        )

        assert found == set()

    async def test_it_is_not_merged_into_unrelated_siblings(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Seven of the eight bogus edges pointed at branches that never heard
        of it. Those leak just as much: the reader of feat/oct-1 is served a
        decision written for somebody else's work."""
        found = await _merges(
            monkeypatch, reachable={"feat/oct-1": ["feat/empty", "master"]},
        )

        assert found == set()


@pytest.mark.asyncio
class TestWhatMustStillBeSeen:
    async def test_a_real_merge_survives(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A merge commit brings the source in as a SECOND parent, so its tip is
        reachable but not on the first-parent chain. This is the whole point of
        the pass and the case it must never lose."""
        merged = _ref("feat/done", "sha-done")
        found = await _merges(
            monkeypatch,
            reachable={"master": ["feat/done"]},
            chains={"sha-master": {"sha-master", "sha-older"}},
            refs=[MASTER, merged],
        )

        assert found == {("feat/done", "master")}

    async def test_the_default_is_still_never_a_source(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The name guard stays as a floor: when git cannot answer — a shallow
        clone truncates the chain — the commonest bogus edge is still refused."""
        found = await _merges(
            monkeypatch,
            reachable={"feat/oct-1": ["master"]},
            chains={},
        )

        assert found == set()

    async def test_a_branch_is_never_merged_into_itself(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _merges(
            monkeypatch, reachable={"feat/oct-1": ["feat/oct-1"]},
        )

        assert found == set()

    async def test_an_unreadable_chain_keeps_todays_behaviour(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Degrading toward the old answer is acceptable; degrading toward
        dropping real merges is not, and this pins which way it goes."""
        merged = _ref("feat/done", "sha-done")
        found = await _merges(
            monkeypatch,
            reachable={"master": ["feat/done"]},
            chains={},
            refs=[MASTER, merged],
        )

        assert found == {("feat/done", "master")}
