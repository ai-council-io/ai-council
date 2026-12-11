"""A repository whose history names a merge for nearly every PAIR of branches (ADR-168).

## What the stand showed (2026-09-25)

The first pass of the new code on the stand's mirror of ``huge-crm`` reached its authoritative write —
which the old code never did, dying in the content-merge search first — and the write failed:

    sync_branches: project_id=a3000000… branches=2599 merges=1010127
    huge-crm: (<Status.UNAVAILABLE: 14>, 'Neo.TransientError.General.OutOfMemoryError: Java heap
          space', None)

One transaction carrying a million ``MERGED_INTO`` edges, against the 1.5 GB heap production runs
too. The repository's branches were not written at all, and every hourly pass would have repeated
it on the production database. big-crm (944 branches, 89 692 pairs) wrote fine.

The million is not a million merges. Reachability names "merged into" wherever one branch's tip is
in another's history, and a merge carries along everything its source already held, so the pairs
are the transitive closure of the merges. D15 removes only what already reached the DEFAULT
branch. In ``huge-crm`` task branches back-merge release lines that hold work from 2016 never merged
into ``develop`` — ``#1090`` sits inside 1 455 of 2 599 branches — and not one pair points into
``master`` (measured 2026-09-25; an earlier version of this docstring blamed a second line beside
``develop``, and the measurement refuted it). The fixture below produces the same kind of pair by
the shortest route: features merged into ``release``, branches cut from ``release`` after, each
later branch holding the features through a merge commit's second parent.

## What each test holds

* git merges travel in writes of a bounded size — the authoritative write carries at most one
  chunk, the rest follow as additive writes, and every pair is written exactly once;
* the merges that decide what a DELETION means — the forge's and the vanished branches' — stay in
  the authoritative write, the same transaction as the deletion (ADR-105);
* past a cap, only the merges into the default branch are written (at most one per branch), the
  withheld count is said in the pass's errors, the branches are written and the pass still lands;
* a chunk that fails AFTER the branches are written — the chunks are a new place for the write to
  fail — leaves the pass unlanded and named in its errors, and the next pass writes every pair.
  Landed, it would let the fast path skip the repository with those pairs never written.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import SyncBranchesRequest, SyncBranchesResponse
from grpclib import GRPCError
from grpclib.const import Status
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync

from tests.unit.test_orchestrator.branch_sweep_repo import (
    PID,
    REPO,
    SweepGraph,
    commit,
    git,
    sweeping,
    vanish,
)

#: The miniature: three features merged into ``release`` (one of them into ``main`` too), then
#: four branches cut from ``release``. Reachability names the two features ``main`` never took
#: "merged into" every one of the four — eight pairs no human merged — beside the four real merges.
FEATURES = 3
CUT_AFTER = 4


def _build(repo: Path) -> None:
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "base.txt", "base")
    git(repo, "checkout", "-q", "-b", "release")
    for i in range(FEATURES):
        git(repo, "checkout", "-q", "-b", f"f{i}", "release")
        commit(repo, f"f{i}.txt", str(i))
        git(repo, "checkout", "-q", "release")
        git(repo, "merge", "-q", "--no-ff", "-m", f"merge f{i}", f"f{i}")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge f0", "f0")
    for c in range(CUT_AFTER):
        git(repo, "checkout", "-q", "-b", f"c{c}", "release")
        commit(repo, f"c{c}.txt", str(c))
    git(repo, "checkout", "-q", "main")


async def _sweep(graph: SweepGraph, clones: Path) -> BranchSyncResult:
    with sweeping(graph, clones):
        return await mod.sync_project_branches(
            PID, [RepoToSync(name="r", repo_id=REPO, default_branch="main")],
        )


def _git_pairs(
    graph: SweepGraph, writes: list[SyncBranchesRequest] | None = None,
) -> list[tuple[str, str]]:
    """Every ordinary-merge pair the sweep sent, in the order it sent them, duplicates kept."""
    return [
        (merge.source, merge.target)
        for write in (graph.writes if writes is None else writes)
        for merge in write.merges if merge.kind == "merge"
    ]


class _FailsOnAChunk(SweepGraph):
    """graph-service takes the authoritative write, then fails the Nth additive one — by going
    away, or by refusing it. Today it refuses only an empty AUTHORITATIVE report, so the second is
    a contract the sweep honours rather than a case it has met: ``refused`` is in every answer.

    The failed write is not recorded: what the graph holds is what it answered.
    """

    def __init__(self, *, fail_additive: int, how: str) -> None:
        super().__init__()
        self.fail_additive = fail_additive
        self.how = how

    async def sync_branches(self, req: SyncBranchesRequest) -> SyncBranchesResponse:
        if req.additive and len(self.additive()) + 1 == self.fail_additive:
            self.fail_additive = 0
            if self.how == "refused":
                return SyncBranchesResponse(refused="refused by the test")
            raise GRPCError(Status.UNAVAILABLE, "graph-service went away")
        return await super().sync_branches(req)


@pytest.mark.asyncio
class TestAMergeSetTheGraphCannotHoldIsNotSentWhole:
    async def test_the_fixture_names_a_merge_for_every_pair(self, tmp_path: Path) -> None:
        """The control: without the bound, the miniature is the defect — every feature "merged"
        into every branch cut after it, in one write."""
        clones = tmp_path / "clones"
        _build(clones / PID / "r")
        graph = SweepGraph()

        await _sweep(graph, clones)

        pairs = set(_git_pairs(graph))
        # f0 reached the default too, so D15 already calls its descent inheritance; f1 and f2 did
        # not, and nothing tells their descent from a merge — the filter knows one trunk only.
        invented = {(f"f{i}", f"c{c}") for i in range(1, FEATURES) for c in range(CUT_AFTER)}
        assert invented <= pairs, "the miniature no longer reproduces the pairs reachability invents"
        assert not {("f0", f"c{c}") for c in range(CUT_AFTER)} & pairs
        assert ("f0", "main") in pairs
        assert len(graph.authoritative()) == 1

    async def test_merges_travel_in_writes_of_a_bounded_size_each_pair_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clones = tmp_path / "clones"
        _build(clones / PID / "r")
        graph = SweepGraph()
        monkeypatch.setattr(mod, "MERGE_WRITE_CHUNK", 4)

        await _sweep(graph, clones)

        sizes = [
            sum(1 for merge in write.merges if merge.kind == "merge") for write in graph.writes
        ]
        assert max(sizes) <= 4, sizes  # noqa: PLR2004 — the chunk set above
        pairs = _git_pairs(graph)
        assert len(pairs) == len(set(pairs)), "a pair was sent twice"
        assert len(pairs) > 4, "control: more pairs than one chunk, or nothing was chunked"  # noqa: PLR2004
        # The branches are in the one authoritative write, and it comes first.
        [first, *rest] = graph.writes
        assert not first.additive and first.branches
        assert all(write.additive and not write.branches for write in rest)

    async def test_the_merges_a_deletion_depends_on_stay_in_the_authoritative_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """MARK_DELETED reads a vanished branch's merge edges to decide merged or deleted — in the
        same transaction. A rescue split off into a later write would archive its knowledge."""
        clones = tmp_path / "clones"
        repo = clones / PID / "r"
        _build(repo)
        graph = SweepGraph(vanish(repo, 2, merged=1))
        monkeypatch.setattr(mod, "MERGE_WRITE_CHUNK", 1)

        await _sweep(graph, clones)

        [authoritative] = graph.authoritative()
        rescued = {(m.source, m.target) for m in authoritative.merges}
        assert ("gone0", "main") in rescued
        later = {(m.source, m.target) for w in graph.additive() for m in w.merges}
        assert ("gone0", "main") not in later

    async def test_past_the_cap_only_merges_into_the_default_are_written_and_it_is_said(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clones = tmp_path / "clones"
        repo = clones / PID / "r"
        _build(repo)
        graph = SweepGraph()
        monkeypatch.setattr(mod, "GIT_MERGES_CAP", 5)

        result = await _sweep(graph, clones)

        pairs = _git_pairs(graph)
        assert pairs == [("f0", "main")], pairs
        [authoritative] = graph.authoritative()
        branches = set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())
        assert {spec.name for spec in authoritative.branches} == branches
        said = [error for error in result.errors if "not written" in error]
        assert said, result.errors
        assert "into main" in said[0] and "of" in said[0], said[0]
        # A standing property of this repository, not an undecided question: the pass lands, or
        # the fast path would never skip a pass whose refs did not move.
        assert graph.landed()

    @pytest.mark.parametrize(("how", "said"), [
        ("raised", "graph-service went away"),
        ("refused", "refused by the test"),
    ])
    async def test_a_chunk_that_fails_leaves_the_pass_unlanded_and_the_next_writes_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, said: str,
    ) -> None:
        clones = tmp_path / "clones"
        _build(clones / PID / "r")
        monkeypatch.setattr(mod, "MERGE_WRITE_CHUNK", 2)
        control = SweepGraph()
        await _sweep(control, clones)
        everything = set(_git_pairs(control))
        assert len(control.additive()) >= 2, "control: the failure below needs a second chunk"  # noqa: PLR2004

        graph = _FailsOnAChunk(fail_additive=2, how=how)
        first = await _sweep(graph, clones)

        named = first.errors if how == "raised" else first.refused
        assert [line for line in named if said in line and line.startswith("r:")], (
            first.errors, first.refused,
        )
        assert graph.authoritative(), "the branches were written before the chunk failed"
        assert set(_git_pairs(graph)) < everything, "control: the failed chunk's pairs are missing"
        assert not graph.landed(), "a pass that lost a chunk landed — the fast path would skip it"

        sent_before = len(graph.writes)
        second = await _sweep(graph, clones)

        assert not second.errors, second.errors
        assert set(_git_pairs(graph, graph.writes[sent_before:])) == everything
        assert graph.landed()
