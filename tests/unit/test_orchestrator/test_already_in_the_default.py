"""Work already in the default arrives by descent, however it got there (D15).

The first-parent rule (D12) tells descent from a merge by asking whether the
source's tip sits on the target's own trunk. That is right for everything a
branch grew out of directly, and it misses one shape: a branch MERGED into the
default earlier arrives in every branch cut from the default afterwards through
the merge commit's SECOND parent — off-trunk, and therefore looking exactly like
a merge the new branch performed itself.

Live on ``git_test`` (2026-08-02, eighth run): ``feat/oct-1`` and ``feat/oct-2``
had been merged into master by an octopus commit. Three branches were then cut
from master, and the sweep recorded six fresh ``MERGED_INTO`` edges — each one
claiming a branch had merged work it had simply inherited.

Not a leak: those readers see that knowledge through master either way, so
visibility is identical. It is noise, and noise that grows with every merge times
every branch created after it — the exact cost ``_merges_from_git`` refuses to
pay elsewhere, and a lie on the screen a human reads to check Council against
the repository.

The fact: if the source is already contained in the DEFAULT branch, then every
branch descending from the default has it by descent, so a merge into a
non-default target adds nothing. The default itself is exempt — that is where
the real merge landed, and suppressing it there would destroy the record.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.branch_witness import BranchHistory


def _ref(name: str, sha: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=sha)


MASTER = _ref("master", "sha-master")
OCT = _ref("feat/oct", "sha-oct")
NEW = _ref("s8/a", "sha-new")
REFS = [MASTER, OCT, NEW]


async def _merges(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reachable: dict[str, list[str]],
    in_default: set[str],
    trunks: dict[str, set[str]] | None = None,
    default_branch: str = "master",
) -> set[tuple[str, str]]:
    async def _merged_into(
        _repo: Path, *, target: BranchRef, candidates: list[str],
    ) -> list[str]:
        return [c for c in reachable.get(target.name, []) if c in candidates]

    async def _contained_in(
        _repo: Path, *, target: BranchRef, candidates: list[BranchRef], **_: object,
    ) -> list[str]:
        # `**_`: the pass also hands over a progress callback, one beat per branch (ADR-168).
        if target.name != default_branch:
            return []
        return [c.name for c in candidates if c.name in in_default]

    monkeypatch.setattr(mod, "merged_into", _merged_into)
    monkeypatch.setattr(mod, "contained_in", _contained_in)
    specs = await mod._merges_from_git(  # noqa: SLF001
        Path("/nowhere"), REFS, default_branch, BranchHistory(trunks=trunks or {}),
    )
    return {(s.source, s.target) for s in specs}


@pytest.mark.asyncio
class TestABranchAlreadyInTheDefault:
    async def test_it_is_not_merged_into_a_branch_cut_afterwards(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The live case: six edges out of one octopus merge."""
        found = await _merges(
            monkeypatch,
            reachable={"s8/a": ["feat/oct"]},
            in_default={"feat/oct"},
        )

        assert found == set()

    async def test_the_merge_into_the_default_itself_survives(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Where the work actually landed. Suppressing it here would destroy the
        record the whole pass exists to keep."""
        found = await _merges(
            monkeypatch,
            reachable={"master": ["feat/oct"]},
            in_default={"feat/oct"},
        )

        assert found == {("feat/oct", "master")}


@pytest.mark.asyncio
class TestWhatMustStillBeSeen:
    async def test_a_merge_between_two_feature_branches_survives(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Work NOT yet in the default has reached the target one way only."""
        found = await _merges(
            monkeypatch,
            reachable={"s8/a": ["feat/oct"]},
            in_default=set(),
        )

        assert found == {("feat/oct", "s8/a")}

    async def test_descent_along_the_trunk_is_still_filtered(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """D12 must keep working: this branch grew out of that commit."""
        found = await _merges(
            monkeypatch,
            reachable={"s8/a": ["master"]},
            in_default=set(),
            trunks={"s8/a": {"sha-master"}},
        )

        assert found == set()

    async def test_no_default_branch_filters_nothing_new(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A repository whose default is unknown must not lose real merges —
        the same rule the other guards follow."""
        found = await _merges(
            monkeypatch,
            reachable={"s8/a": ["feat/oct"]},
            in_default={"feat/oct"},
            default_branch="",
        )

        assert found == {("feat/oct", "s8/a")}
