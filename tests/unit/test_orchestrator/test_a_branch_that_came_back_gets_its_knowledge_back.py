"""The sweep gives back knowledge a false deletion hid, and stops making false deletions (ADR-167).

## What production showed (2026-09-25)

Twenty live entries of ``big-crm`` were invisible to every reader, their author included.
Each was anchored on a branch that had passed through ``deleted`` and come back — under a new
incarnation, which the visibility predicate compares against the anchor's. Every one of those
branches had come back on the SAME line: the anchor's commit was an ancestor of the branch's tip.
The deletions themselves were false: the batched mirror (ADR-115) had not fetched those heads yet,
and the sweep read "absent from the clone" as "gone from the forge".

## What each test holds, on real git

* an anchor whose commit is on the branch's line is re-admitted; one on another line (a reused
  name) is not, and is not counted as undecided either; one git cannot place, and one the graph
  calls unprovable, are counted as undecided;
* the branch tip comes from the clone's ref, and from the graph's record when the ref is gone;
* the repair runs before inference, so a pass that runs out of budget still repairs;
* a forge repository whose mirror left no record defers every deletion, and one whose record names
  a head it has not fetched defers that head — and the vanished-branch rescue skips exactly what
  the graph defers, while a local repository and a vouched-for absence are treated as before.

Only the ranking and graph-service are doubled (``branch_sweep_repo``); git is real.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import StaleAnchor
from orchestrator_service.activities import clone_repo
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync

from tests.unit.test_orchestrator.branch_sweep_repo import (
    PID,
    REPO,
    SweepGraph,
    build,
    commit,
    git,
    sweeping,
)

_MISSING = "0123456789abcdef0123456789abcdef01234567"


def _anchor(
    name: str, branch: str, commit_sha: str, *, tip: str = "", provable: bool = True,
) -> StaleAnchor:
    return StaleAnchor(
        entry_fqn=f"{PID}::knowledge/note/{name}", branch=branch, commit_sha=commit_sha,
        anchor_state="anchored" if provable else "pending",
        anchor_incarnation="1", branch_incarnation="2", branch_tip_sha=tip, provable=provable,
    )


async def _sweep(graph: SweepGraph, clones: Path, repo: RepoToSync | None = None) -> BranchSyncResult:
    with sweeping(graph, clones):
        return await mod.sync_project_branches(
            PID, [repo or RepoToSync(name="r", repo_id=REPO, default_branch="main")],
        )


def _readmitted(graph: SweepGraph) -> list[str]:
    return [a.entry_fqn.rsplit("/", 1)[-1] for req in graph.readmissions for a in req.anchors]


@pytest.fixture
def clones(tmp_path: Path) -> Path:
    root = tmp_path / "clones"
    build(root / PID / "r", branches=2)
    return root


@pytest.mark.asyncio
class TestKnowledgeOnTheSameLineComesBack:
    async def test_git_decides_each_anchor(self, clones: Path) -> None:
        repo = clones / PID / "r"
        graph = SweepGraph()
        graph.stale = [
            # `line` is where b00 was cut from: its tip is in b00's history.
            _anchor("same-line", "b00", git(repo, "rev-parse", "line")),
            # `sq` never reached b01: the name was reused by other work (D7 must still hold).
            _anchor("other-line", "b01", git(repo, "rev-parse", "sq")),
            # A commit this clone never had: git cannot say, so the pass does not either.
            _anchor("missing-object", "b00", _MISSING),
            # No commit at all — the graph says so, and the pass does not re-derive it.
            _anchor("pending", "b00", "", provable=False),
        ]

        result = await _sweep(graph, clones)

        assert _readmitted(graph) == ["same-line"]
        [sent] = [a for req in graph.readmissions for a in req.anchors]
        assert (sent.branch, sent.from_incarnation, sent.to_incarnation) == ("b00", "1", "2")
        assert (result.anchors_readmitted, result.anchors_undecided) == (1, 2)
        assert result.errors == []

    async def test_the_graph_s_tip_stands_in_for_a_ref_the_clone_lost(self, clones: Path) -> None:
        repo = clones / PID / "r"
        git(repo, "checkout", "-q", "-b", "gone", "main")
        commit(repo, "gone.txt", "gone")
        gone_tip = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "main")
        git(repo, "branch", "-q", "-D", "gone")  # the ref goes; the object stays until gc
        base = git(repo, "rev-list", "--max-parents=0", "main")
        graph = SweepGraph()
        graph.stale = [
            _anchor("by-recorded-tip", "gone", base, tip=gone_tip),
            # Control: with no tip anywhere there is nothing to compare, so it is undecided.
            _anchor("no-tip-at-all", "gone", base, tip=""),
        ]

        result = await _sweep(graph, clones)

        assert _readmitted(graph) == ["by-recorded-tip"]
        assert result.anchors_undecided == 1

    async def test_the_repair_runs_even_when_inference_runs_out(
        self, clones: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The pass that died on production died later than this step: it must not depend on
        the rest of the pass finishing."""
        repo = clones / PID / "r"
        graph = SweepGraph()
        graph.stale = [_anchor("same-line", "b00", git(repo, "rev-parse", "line"))]
        monkeypatch.setattr(mod, "INFER_PHASE_S", -1)  # the soft stop fires before any ranking

        result = await _sweep(graph, clones)

        assert graph.authoritative() == [], "control: this pass really did not write the graph"
        assert result.branches_pending > 0
        assert _readmitted(graph) == ["same-line"]
        assert result.anchors_readmitted == 1
        # No write reached the graph, so no deferral was measured — and none is claimed.
        assert result.deletions_deferred is None

    async def test_nothing_stale_is_measured_as_zero(self, clones: Path) -> None:
        result = await _sweep(SweepGraph(), clones)
        assert (result.anchors_readmitted, result.anchors_undecided) == (0, 0)


def _merged_and_deleted(repo: Path) -> dict[str, str]:
    """A branch merged into main and then deleted: the vanished-branch rescue's own case."""
    git(repo, "checkout", "-q", "-b", "merged0", "main")
    commit(repo, "m0.txt", "m0")
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge merged0", "merged0")
    git(repo, "branch", "-q", "-D", "merged0")
    return {"repo_id": REPO, "name": "merged0", "status": "active", "tip_sha": tip, "parent": "main"}


def _record_mirror(repo: Path, *, absent: list[str]) -> None:
    path = clone_repo._mirror_state_path(repo)
    assert path is not None
    path.write_text(json.dumps({
        "listed_at": "2026-09-25T09:00:00+00:00", "forge_heads": 7, "absent": absent,
    }))


_FORGE = RepoToSync(
    name="r", repo_id=REPO, default_branch="main", provider="gitlab", provider_repo_id="42",
)


def _rescued(graph: SweepGraph) -> set[str]:
    [write] = graph.authoritative()
    return {merge.source for merge in write.merges}


@pytest.mark.asyncio
class TestADeletionNeedsTheMirrorsWord:
    async def test_a_forge_clone_without_a_record_defers_every_deletion(self, clones: Path) -> None:
        graph = SweepGraph(known=[_merged_and_deleted(clones / PID / "r")])
        graph.deferred_answer = 1

        result = await _sweep(graph, clones, _FORGE)

        [write] = graph.authoritative()
        assert write.deletions_deferred.startswith("the branch mirror has not listed")
        assert list(write.unmirrored) == []
        assert "merged0" not in _rescued(graph), "the rescue judged a branch the graph defers"
        assert result.deletions_deferred == 1

    async def test_a_head_the_mirror_has_not_fetched_waits(self, clones: Path) -> None:
        repo = clones / PID / "r"
        graph = SweepGraph(known=[_merged_and_deleted(repo)])
        _record_mirror(repo, absent=["merged0"])

        await _sweep(graph, clones, _FORGE)

        [write] = graph.authoritative()
        assert (list(write.unmirrored), write.deletions_deferred) == (["merged0"], "")
        assert "merged0" not in _rescued(graph)

    async def test_a_vouched_for_absence_is_a_vanished_branch(self, clones: Path) -> None:
        """The control for both tests above: the record says the forge no longer has it."""
        repo = clones / PID / "r"
        graph = SweepGraph(known=[_merged_and_deleted(repo)])
        _record_mirror(repo, absent=[])

        result = await _sweep(graph, clones, _FORGE)

        [write] = graph.authoritative()
        assert (list(write.unmirrored), write.deletions_deferred) == ([], "")
        assert "merged0" in _rescued(graph), "the rescue must still find a real merge"
        assert result.deletions_deferred == 0

    async def test_a_local_repository_needs_no_mirror(self, clones: Path) -> None:
        graph = SweepGraph(known=[_merged_and_deleted(clones / PID / "r")])

        await _sweep(
            graph, clones, RepoToSync(name="r", repo_id=REPO, default_branch="main", provider="local"),
        )

        [write] = graph.authoritative()
        assert (list(write.unmirrored), write.deletions_deferred) == ([], "")
        assert "merged0" in _rescued(graph)
