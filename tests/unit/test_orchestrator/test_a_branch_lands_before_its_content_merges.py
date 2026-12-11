"""A branch reaches the graph whatever becomes of the content-merge pass (ADR-168).

## What production showed (2026-09-25)

A review of ``PROJ-10387`` could not start: the branch was not in the graph. The sweep had read it
and ranked it — and then died in the squash-merge detection, one step BEFORE the only write, so the
graph never received it. It had not received any branch of ``big-crm`` since 2026-09-22.

Detecting a squash merge is the optional half of a pass: a branch whose squash nobody has noticed
yet stays ``active``, which is exactly what it was before the pass, and the next pass asks again.
Knowing the branch EXISTS is the half everything else waits on. So the authoritative write comes
first for every repository, and content merges follow as an additive write of edges only.

## What each test holds

* a content pass that cannot finish — git cannot diff, or the phase ran out of time — still
  leaves every branch written, does not mark the pass landed, and the next pass finishes the job;
* a squash the FORGE already reported keeps the forge's merge commit (the content pass knows only
  the target's tip, and re-anchoring needs the real commit);
* every repository of a project is written before any of them starts its content pass;
* a landed pass leaves an answer for EVERY branch in the inference cache — its landing batch used
  to carry only the tail since the last write, and graph-service drops every record the landing
  batch does not name.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import MergeSpec
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync

from tests.git_branches_modules import patch_everywhere
from tests.unit.test_orchestrator.branch_sweep_repo import (
    PID,
    REPO,
    SweepGraph,
    build,
    git,
    sweeping,
)

OTHER = "8b4e7723-842c-43ba-b80a-c07ece96b594"


def _refs(repo: Path) -> set[str]:
    return set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


async def _sweep(graph: SweepGraph, clones: Path, *repos: RepoToSync) -> BranchSyncResult:
    with sweeping(graph, clones):
        return await mod.sync_project_branches(
            PID, list(repos) or [RepoToSync(name="r", repo_id=REPO, default_branch="main")],
        )


def _pairs(merges: Sequence[MergeSpec]) -> set[tuple[str, str, str]]:
    return {(merge.source, merge.target, merge.kind) for merge in merges}


@pytest.mark.asyncio
class TestTheBranchesLandFirst:
    async def test_a_content_pass_git_cannot_finish_leaves_every_branch_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clones = tmp_path / "clones"
        repo = clones / PID / "r"
        build(repo, branches=3)
        graph = SweepGraph()

        async def _git_cannot(*_a: object, **_k: object) -> None:
            return None

        with monkeypatch.context() as broken:
            patch_everywhere(broken, "_diff_patch_ids", _git_cannot)
            first = await _sweep(graph, clones)

        [write] = graph.authoritative()
        assert {spec.name for spec in write.branches} == _refs(repo)
        assert graph.additive() == [], "nothing was decided, so nothing may be claimed"
        assert not graph.landed(), "a pass whose merges are unfinished has not landed"
        assert first.converged is False

        second = await _sweep(graph, clones)

        assert ("sq", "main", "squash") in _pairs(graph.additive()[-1].merges)
        assert graph.landed()
        assert second.converged is True

    async def test_a_content_phase_that_runs_out_of_time_is_finished_by_the_next_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clones = tmp_path / "clones"
        build(clones / PID / "r", branches=3)
        graph = SweepGraph()

        with monkeypatch.context() as hurried:
            hurried.setattr(mod, "MERGE_PHASE_S", 0)
            first = await _sweep(graph, clones)

        assert len(graph.authoritative()) == 1
        assert graph.additive() == []
        assert not graph.landed()
        assert first.converged is False

        await _sweep(graph, clones)

        assert ("sq", "main", "squash") in _pairs(graph.additive()[-1].merges)
        assert graph.landed()

    async def test_a_refused_write_runs_no_content_pass_and_does_not_land(
        self, tmp_path: Path,
    ) -> None:
        clones = tmp_path / "clones"
        build(clones / PID / "r", branches=2)
        graph = SweepGraph()
        graph.refuse = True

        result = await _sweep(graph, clones)

        assert graph.additive() == []
        assert not graph.landed()
        assert result.refused


@pytest.mark.asyncio
class TestTheForgeKeepsItsMergeCommit:
    async def test_a_squash_the_forge_reported_is_not_written_again_by_content(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The forge knows the real merge commit; the content pass only knows the target's tip.
        An edge written twice keeps whichever props came last, and a squash anchor moved onto the
        tip instead of the merge commit points at the wrong change."""
        clones = tmp_path / "clones"
        build(clones / PID / "r", branches=2)
        graph = SweepGraph()
        forge_commit = "f" * 40

        async def _forge(*_a: object, **_k: object) -> list[MergeSpec]:
            return [MergeSpec(source="sq", target="main", merge_commit_sha=forge_commit, kind="squash")]

        monkeypatch.setattr(mod, "_merges_from_forge", _forge)

        await _sweep(graph, clones)

        [write] = graph.authoritative()
        assert ("sq", "main", "squash") in _pairs(write.merges), "control: the forge's edge landed"
        again = [
            merge for extra in graph.additive() for merge in extra.merges
            if (merge.source, merge.target) == ("sq", "main")
        ]
        assert again == [], "the content pass re-wrote an edge the forge had already carried"


@pytest.mark.asyncio
class TestEveryRepositoryLandsBeforeAnyContentPass:
    async def test_the_authoritative_writes_all_come_first(self, tmp_path: Path) -> None:
        """A content pass that eats the activity's time must not cost a LATER repository its
        branches: one project here has five repositories, and the one written last would lose
        its whole branch dimension to the one before it."""
        clones = tmp_path / "clones"
        build(clones / PID / "first", branches=2)
        build(clones / PID / "second", branches=2)
        graph = SweepGraph()

        await _sweep(
            graph, clones,
            RepoToSync(name="first", repo_id=REPO, default_branch="main"),
            RepoToSync(name="second", repo_id=OTHER, default_branch="main"),
        )

        kinds = ["additive" if write.additive else "authoritative" for write in graph.writes]
        assert kinds.count("authoritative") == 2
        assert kinds.count("additive") == 2, "control: both repositories found their squash"
        assert kinds.index("additive") > max(
            i for i, kind in enumerate(kinds) if kind == "authoritative"
        ), f"a content pass ran before every repository was written: {kinds}"


@pytest.mark.asyncio
class TestALandedPassKeepsEveryAnswer:
    async def test_the_landing_batch_names_every_branch_of_the_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """graph-service drops every record the landing batch does not name — that is how a
        branch that left the repository leaves the cache. The landing batch used to carry only
        the answers since the last intermediate write, so a pass large enough to write in the
        middle landed by deleting most of its own work."""
        clones = tmp_path / "clones"
        repo = clones / PID / "r"
        build(repo, branches=6)
        graph = SweepGraph()
        monkeypatch.setattr(mod, "_INFERENCE_BATCH", 2)

        await _sweep(graph, clones)

        assert graph.landed()
        assert graph.cache.names(PID, REPO) == _refs(repo)
