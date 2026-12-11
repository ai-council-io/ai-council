"""Merge detection must rest on facts, not on inferred parents (E2E, D3+D4).

Both defects found live on `git_test` have one root cause: `_merges_from_git`
filtered descent using `_is_ancestor_branch`, which walks the INFERRED parent
chain. Inference flips exactly when branches merge into one another — after
`e2e/alice` was merged into `e2e/bob`, alice's inferred parent became bob and
bob's became alice — so the guard:

* let through `master -> e2e/alice` and `master -> e2e/bob`, stating that the
  default branch had been merged into two feature branches (D3), and
* suppressed the REAL `e2e/alice -> e2e/bob` merge, because alice appeared to be
  bob's parent (D4).

So the sweep invented two merges and missed the one that happened.

The replacement is factual: the DEFAULT branch is never recorded as merged into
a non-default branch. Every branch cut from it trivially contains its commits,
which is descent — and that relation is already carried, in the right direction,
by `BRANCHED_FROM`.

Descent between two non-default branches may still be recorded as a merge. That
is deliberate: it is cosmetic (the reader of either branch sees the other's
knowledge either way, so visibility is unaffected), whereas the inference-based
guard that would suppress it demonstrably suppressed real merges too.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod


def _ref(name: str, sha: str = "") -> BranchRef:
    return BranchRef(name=name, tip_sha=sha or f"tip-{name}")


REFS = [_ref("master"), _ref("e2e/alice"), _ref("e2e/bob")]


async def _merges(
    monkeypatch: pytest.MonkeyPatch,
    contained: dict[str, list[str]],
    default_branch: str = "master",
) -> set[tuple[str, str]]:
    """Run the reachability pass with git answering *contained*."""

    async def _merged_into(
        _repo: Path, *, target: BranchRef, candidates: list[str],
    ) -> list[str]:
        return [c for c in contained.get(target.name, []) if c in candidates]

    async def _first_parent_shas(_repo: Path, _tip: str) -> set[str]:
        """These fixtures speak about reachability only; topology is D12's
        subject and has its own suite."""
        return set()

    monkeypatch.setattr(mod, "merged_into", _merged_into)
    monkeypatch.setattr(mod, "first_parent_shas", _first_parent_shas)
    specs = await mod._merges_from_git(  # noqa: SLF001
        Path("/nowhere"), REFS, default_branch,
    )
    return {(s.source, s.target) for s in specs}


@pytest.mark.asyncio
class TestDescentFromTheDefaultBranch:
    async def test_the_default_is_never_merged_into_a_feature(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """D3, as observed: every branch cut from master contains its commits."""
        found = await _merges(
            monkeypatch,
            contained={"e2e/alice": ["master"], "e2e/bob": ["master"]},
        )

        assert found == set()

    async def test_it_survives_whatever_the_inference_says(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The whole point of making the rule factual: the pass cannot even be
        TOLD what the inferred parents are — it stopped taking them."""
        found = await _merges(
            monkeypatch, contained={"e2e/alice": ["master"]},
        )

        assert found == set()


@pytest.mark.asyncio
class TestARealMergeIsRecorded:
    async def test_a_feature_merged_into_a_feature_survives(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """D4: this is what the inference-based guard suppressed."""
        found = await _merges(
            monkeypatch,
            contained={"e2e/bob": ["master", "e2e/alice"]},
        )

        assert found == {("e2e/alice", "e2e/bob")}

    async def test_a_feature_merged_into_the_default_survives(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The ordinary case, and the one that must never be filtered."""
        found = await _merges(
            monkeypatch,
            contained={"master": ["e2e/alice"]},
        )

        assert found == {("e2e/alice", "master")}

    async def test_both_directions_can_coexist(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _merges(
            monkeypatch,
            contained={"master": ["e2e/alice"], "e2e/bob": ["e2e/alice"]},
        )

        assert found == {("e2e/alice", "master"), ("e2e/alice", "e2e/bob")}


@pytest.mark.asyncio
class TestEdges:
    async def test_a_branch_is_never_merged_into_itself(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _merges(
            monkeypatch, contained={"master": ["master"]},
        )

        assert found == set()

    async def test_no_default_branch_filters_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A repository whose default is unknown must not lose real merges —
        the filter is an anti-noise rule, not a correctness gate."""
        found = await _merges(
            monkeypatch,
            contained={"e2e/bob": ["e2e/alice"]},
            default_branch="",
        )

        assert found == {("e2e/alice", "e2e/bob")}
