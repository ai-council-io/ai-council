"""A branch fast-forwarded into the default is merged — when it was seen carrying work of its own.

ADR-061 amendment 2026-10-28, `knowledge/note/c9ac2fd33c67429b9fd01bd0670b787d`: two branches merged
into ``stable`` by ``git merge --ff-only`` and a push never got ``MERGED_INTO``, because their tips
sit on ``stable``'s first-parent chain and rule D12 reads that as descent. 240 entries were hidden
from the line that holds their work.

The decision is a table over the shapes git leaves; the passes are driven over stubbed git, the
same way their neighbours' tests are (``test_descent_not_merge.py``, ``test_vanished_plain_merge.py``).
The real-git half — a ``--depth=50`` clone, passes in sequence — is
``test_a_fast_forward_is_seen_through_a_shallow_clone.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import MergeSpec
from ai_council_shared.branch_vocabulary import MERGE_KIND_FAST_FORWARD
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.branch_witness import (
    BranchHistory,
    fast_forward_into_default,
    merge_proof,
    own_work_seen,
)

from tests.unit.test_orchestrator.vanished_pass_fakes import equivalent, holding

# stable ── s1 ── w ── t        feat/ff was cut at s1, carried w and t, and stable was fast-forwarded
#                                to t: both commits are now on stable's first-parent chain.
STABLE_TRUNK = {"s1", "w", "t"}


@pytest.mark.parametrize(
    ("source", "target", "trunk", "own_work", "merged"),
    [
        pytest.param("feat/ff", "stable", STABLE_TRUNK, {"feat/ff": frozenset({"w"})}, True,
                     id="fast-forward after the branch was seen ahead"),
        pytest.param("feat/ff", "stable", STABLE_TRUNK, {"feat/ff": frozenset({"t"})}, True,
                     id="the witness is the tip that landed"),
        pytest.param("feat/empty", "stable", STABLE_TRUNK, {}, False,
                     id="an empty branch was never ahead (D12)"),
        pytest.param("feat/caught-up", "stable", STABLE_TRUNK, {"feat/caught-up": frozenset()}, False,
                     id="a branch that only caught up with the default"),
        pytest.param("feat/abandoned", "stable", STABLE_TRUNK, {"feat/abandoned": frozenset({"x"})},
                     False, id="seen ahead with work the default never took, then reset back"),
        pytest.param("feat/ff", "stable", {"s1", "r"}, {"feat/ff": frozenset({"w"})}, False,
                     id="the default was rewritten and no longer holds the witness"),
        pytest.param("feat/ff", "stable", {"t"}, {"feat/ff": frozenset({"w"})}, False,
                     id="a shallow chain that stops above the witness answers nothing"),
        pytest.param("feat/ff", "feat/other", STABLE_TRUNK, {"feat/ff": frozenset({"w"})}, False,
                     id="into another branch the witness proves nothing"),
        pytest.param("stable", "stable", STABLE_TRUNK, {"stable": frozenset({"w"})}, False,
                     id="the default is not merged into itself"),
    ],
)
def test_the_decision(
    source: str, target: str, trunk: set[str], own_work: dict[str, frozenset[str]], merged: bool,
) -> None:
    assert fast_forward_into_default(source, target, "stable", trunk, own_work) is merged


def test_no_default_known_decides_nothing() -> None:
    assert not fast_forward_into_default("feat/ff", "", "", STABLE_TRUNK, {"feat/ff": frozenset({"w"})})


def _ref(name: str, tip: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=tip)


REFS = [
    _ref("stable", "s1"),
    _ref("feat/ahead", "w"),        # holds s1 and is not it: strictly ahead
    _ref("feat/empty", "s1"),       # on the default's tip: not ahead (D12)
    _ref("feat/behind", "s0"),      # does not hold s1
    _ref("feat/gone", ""),          # no tip read: nothing to say
]


class TestTheObservation:
    def test_only_a_branch_strictly_ahead_is_seen(self) -> None:
        assert own_work_seen(REFS, "stable", {"s1", "w"}) == {"feat/ahead": "w"}

    def test_git_that_could_not_answer_sees_nothing(self) -> None:
        assert own_work_seen(REFS, "stable", None) == {}

    def test_no_default_branch_in_the_refs_sees_nothing(self) -> None:
        assert own_work_seen(REFS, "main", {"s1", "w"}) == {}


@pytest.mark.asyncio
class TestTheGitPass:
    """``_merges_from_git``: the D12 skip yields to a witness, and to nothing else."""

    async def _merges(
        self, monkeypatch: pytest.MonkeyPatch, own_work: dict[str, frozenset[str]],
    ) -> list[MergeSpec]:
        refs = [_ref("stable", "t"), _ref("feat/ff", "t"), _ref("feat/empty", "s1")]

        async def _merged_into(_repo: Path, *, target: BranchRef, candidates: list[str]) -> list[str]:
            # Both tips are in stable's history: reachability alone cannot tell them apart.
            return ["feat/ff", "feat/empty"] if target.name == "stable" else []

        async def _contained_in(*_a: object, **_k: object) -> list[str]:
            return ["feat/ff", "feat/empty"]

        monkeypatch.setattr(mod, "merged_into", _merged_into)
        monkeypatch.setattr(mod, "contained_in", _contained_in)
        history = BranchHistory(
            trunks={"stable": STABLE_TRUNK, "feat/ff": STABLE_TRUNK, "feat/empty": {"s1"}},
            own_work=own_work,
        )
        return await mod._merges_from_git(Path("/nowhere"), refs, "stable", history)  # noqa: SLF001

    async def test_a_witnessed_branch_is_merged_as_a_fast_forward(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        merges = await self._merges(monkeypatch, {"feat/ff": frozenset({"w"})})

        assert [(m.source, m.target, m.kind) for m in merges] == [
            ("feat/ff", "stable", MERGE_KIND_FAST_FORWARD),
        ]

    async def test_without_a_witness_descent_stays_descent(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert await self._merges(monkeypatch, {}) == []


@pytest.mark.asyncio
class TestTheVanishedPass:
    """``_merges_from_vanished``: fast-forwarded and deleted in one action — the rescue's D12 skip
    yields to the same witness, so the branch is called merged rather than deleted."""

    async def _merges(
        self, monkeypatch: pytest.MonkeyPatch, own_work: dict[str, frozenset[str]],
    ) -> list[MergeSpec]:
        monkeypatch.setattr(mod, "tips_containing", holding({"master": ["feat/ff"]}))
        monkeypatch.setattr(mod, "content_merged_into", equivalent(None))

        async def _nothing(*_a: object, **_k: object) -> list[str]:
            return []

        monkeypatch.setattr(mod, "content_contained_in", _nothing)
        return await mod._merges_from_vanished(  # noqa: SLF001
            Path("/nowhere"),
            seen=[_ref("master", "tip-master")],
            known_tips={"master": "tip-master", "feat/ff": "tip-feat/ff"},
            parent_of={"feat/ff": "master"},
            default_branch="master",
            history=BranchHistory(
                trunks={"master": {"tip-master", "tip-feat/ff", "w"}}, own_work=own_work,
            ),
        )

    async def test_a_witnessed_branch_is_rescued_as_a_fast_forward(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        merges = await self._merges(monkeypatch, {"feat/ff": frozenset({"w"})})

        assert [(m.source, m.target, m.kind) for m in merges] == [
            ("feat/ff", "master", MERGE_KIND_FAST_FORWARD),
        ]

    async def test_without_a_witness_it_is_not_rescued(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert await self._merges(monkeypatch, {}) == []


class TestWhatCannotBeProvenIsSaid:
    """`merge_proof`: a tip the default holds with no own work ever seen is ``unproven`` — the sweep
    says what it cannot know instead of guessing either way."""

    REFS = [_ref("stable", "t"), _ref("feat/late", "t"), _ref("feat/ff", "t"), _ref("feat/ahead", "z")]

    def test_the_verdicts(self) -> None:
        history = BranchHistory(trunks={"stable": STABLE_TRUNK}, own_work={"feat/ff": frozenset({"w"})})

        assert merge_proof(self.REFS, "stable", history) == {
            "feat/late": "unproven", "feat/ff": "settled", "feat/ahead": "settled",
        }

    def test_a_pass_that_did_not_read_the_default_s_chain_judges_nothing(self) -> None:
        assert merge_proof(self.REFS, "stable", BranchHistory()) is None
