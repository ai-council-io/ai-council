"""A fast-forward into the default, seen through a ``--depth=50`` clone like Council's own.

ADR-061 amendment 2026-10-28. The two passes run on real git, in order, the way the hourly sweep
meets them: one pass while the branch is ahead of the default (the observation), one after the
default was fast-forwarded onto it (the judgement). The clone is shallow on purpose — on 2026-10-28
Council's clone answered "no" to ``merge-base --is-ancestor`` for a DIRECT parent, which is why the
evidence has to be recorded before the merge rather than asked for after it.

Cases: the branch seen ahead and then fast-forwarded (merged); the same without the recorded witness
(not merged — the control that the merge comes from the witness); a branch pushed together with the
fast-forward (never ahead, never merged: it becomes ``merge_unproven`` elsewhere); a default that ran
on past the clone's depth (the witness is beyond the truncated chain: unknown is never yes); and a
branch fast-forwarded and deleted in one action (rescued by the vanished pass).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    BranchSpec,
    ListLineCutoffsResponse,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsResponse,
    SyncBranchesResponse,
)
from ai_council_shared.branch_vocabulary import MERGE_KIND_FAST_FORWARD
from ai_council_shared.git_branches.ancestry import first_parent_shas
from ai_council_shared.git_branches.refs import list_branches
from graph_service.audit import NullAuditEmitter
from graph_service.servicer import GraphServiceImpl
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.branch_witness import BranchHistory

from tests.unit.branch_inference_store_double import InferenceGraph

REPO = "22222222-2222-2222-2222-222222222222"
PROJECT = "11111111-1111-1111-1111-111111111111"

_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


class _World:
    """An origin, a developer's checkout and Council's shallow clone of the origin."""

    def __init__(self, root: Path) -> None:
        self.origin, self.work, self.clone = root / "origin.git", root / "work", root / "clone"
        _git(root, "init", "--bare", "-b", "main", str(self.origin))
        _git(root, "clone", str(self.origin), str(self.work))
        self.commit("base")
        _git(self.work, "push", "origin", "main")
        _git(root, "clone", "--depth=50", "--no-single-branch", f"file://{self.origin}", str(self.clone))
        # Council's clone answers from origin/*; a stale local head would be a second opinion.
        _git(self.clone, "checkout", "--detach")
        _git(self.clone, "branch", "-D", "main")

    def commit(self, name: str) -> str:
        (self.work / name).write_text(name, encoding="utf-8")
        _git(self.work, "add", name)
        _git(self.work, "commit", "-m", name)
        return _git(self.work, "rev-parse", "HEAD")

    def fetch(self) -> None:
        _git(self.clone, "fetch", "--depth=50", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*")

    async def observe(self) -> dict[str, str]:
        refs = (await list_branches(self.clone)).refs
        specs = [BranchSpec(name=r.name, tip_sha=r.tip_sha) for r in refs]
        await mod._observe_own_work(self.clone, refs, specs, "main")  # noqa: SLF001
        return {s.name: s.own_work_sha for s in specs if s.own_work_sha}

    async def merges(self, own_work: dict[str, frozenset[str]]) -> set[tuple[str, str, str]]:
        refs = (await list_branches(self.clone)).refs
        history = BranchHistory(
            trunks={r.name: await first_parent_shas(self.clone, r.tip_sha) for r in refs}, own_work=own_work,
        )
        found = await mod._merges_from_git(self.clone, refs, "main", history)  # noqa: SLF001
        return {(m.source, m.target, m.kind) for m in found}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    # A landed pass keeps its patch-id memory under the clones directory: this test's own.
    monkeypatch.setattr(mod.settings, "clones_dir", tmp_path / "clones")
    return _World(tmp_path)


def _cut(world: _World, branch: str, *commits: str) -> str:
    _git(world.work, "checkout", "-b", branch, "main")
    tip = ""
    for name in commits:
        tip = world.commit(name)
    _git(world.work, "checkout", "main")
    return tip


def _fast_forward(world: _World, branch: str) -> None:
    _git(world.work, "merge", "--ff-only", branch)


@pytest.mark.asyncio
class TestTheSweepSeesItThroughTheShallowClone:
    async def test_a_branch_seen_ahead_and_then_fast_forwarded_is_merged(self, world: _World) -> None:
        tip = _cut(world, "feat/ff", "f1", "f2")
        _git(world.work, "push", "origin", "feat/ff")
        world.fetch()
        seen = await world.observe()
        assert seen == {"feat/ff": tip}

        _fast_forward(world, "feat/ff")
        _git(world.work, "push", "origin", "main")
        world.fetch()

        assert await world.merges({"feat/ff": frozenset({tip})}) == {
            ("feat/ff", "main", MERGE_KIND_FAST_FORWARD),
        }

    async def test_without_the_recorded_witness_it_is_descent(self, world: _World) -> None:
        """The control: the merge comes from the witness, not from the shape."""
        _cut(world, "feat/ff", "f1", "f2")
        _fast_forward(world, "feat/ff")
        _git(world.work, "push", "origin", "main", "feat/ff")
        world.fetch()

        assert ("feat/ff", "main", MERGE_KIND_FAST_FORWARD) not in await world.merges({})

    async def test_a_branch_pushed_with_its_fast_forward_was_never_ahead(self, world: _World) -> None:
        _cut(world, "feat/late", "g1")
        _fast_forward(world, "feat/late")
        _git(world.work, "push", "origin", "main", "feat/late")
        world.fetch()

        assert await world.observe() == {}

    async def test_a_witness_past_the_clones_depth_is_not_read_as_merged(self, world: _World) -> None:
        tip = _cut(world, "feat/old", "o1")
        _git(world.work, "push", "origin", "feat/old")
        world.fetch()
        assert await world.observe() == {"feat/old": tip}
        _fast_forward(world, "feat/old")
        for n in range(60):
            world.commit(f"later-{n}")
        _git(world.work, "push", "origin", "main")
        _git(world.work, "branch", "-f", "feat/old", "main")   # the branch follows, on the default's tip
        _git(world.work, "push", "-f", "origin", "feat/old")
        world.fetch()
        # With the whole history the witness IS on main's trunk: only the depth hides it here.
        assert tip in _git(world.work, "rev-list", "--first-parent", "main").split()

        assert ("feat/old", "main", MERGE_KIND_FAST_FORWARD) not in await world.merges(
            {"feat/old": frozenset({tip})},
        )

    async def test_fast_forwarded_and_deleted_in_one_action_is_rescued(self, world: _World) -> None:
        tip = _cut(world, "feat/gone", "d1")
        _git(world.work, "push", "origin", "feat/gone")
        world.fetch()
        assert await world.observe() == {"feat/gone": tip}

        _fast_forward(world, "feat/gone")
        _git(world.work, "push", "origin", "main", ":feat/gone")
        world.fetch()
        refs = (await list_branches(world.clone)).refs
        assert "feat/gone" not in {r.name for r in refs}

        found = await mod._merges_from_vanished(  # noqa: SLF001
            world.clone, seen=refs, known_tips={"feat/gone": tip}, parent_of={"feat/gone": "main"},
            default_branch="main",
            history=BranchHistory(
                trunks={r.name: await first_parent_shas(world.clone, r.tip_sha) for r in refs},
                own_work={"feat/gone": frozenset({tip})},
            ),
        )

        assert [(m.source, m.target, m.kind) for m in found] == [("feat/gone", "main", MERGE_KIND_FAST_FORWARD)]


class _Graph:
    """graph-service as two sweep passes meet it: the inference cache answered by the real servicer,
    and the branch rows kept the way ``UPSERT_BRANCHES`` keeps them — an empty witness keeps the stored
    one (pinned on Neo4j in ``test_a_branch_keeps_the_own_work_it_was_seen_carrying_neo4j.py``), and the
    listing carries it as ``own_work`` (the same file pins the real listing's key)."""

    def __init__(self) -> None:
        self._servicer = GraphServiceImpl(repository=InferenceGraph(), audit=NullAuditEmitter())  # type: ignore[arg-type]
        self.rows: dict[str, dict[str, Any]] = {}
        self.merges: list[tuple[str, str, str]] = []
        self.proofs_sent: dict[str, str] = {}

    async def get_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        return await self._servicer.get_branch_inference(req)

    async def record_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        return await self._servicer.record_branch_inference(req)

    async def list_stale_anchors(self, *_a: object, **_k: object) -> ListStaleAnchorsResponse:
        return ListStaleAnchorsResponse()

    async def list_unplaced_anchors(self, *_a: object, **_k: object) -> ListUnplacedAnchorsResponse:
        # After the write (BR-3.1c): no anchor here waits for git to place it.
        return ListUnplacedAnchorsResponse()

    async def list_line_cutoffs(self, *_a: object, **_k: object) -> ListLineCutoffsResponse:
        # After the merges (BR-3.2): no fork and no merge here waits for git.
        return ListLineCutoffsResponse()

    async def get_branches(self, _req: Any) -> SimpleNamespace:  # noqa: ANN401
        return SimpleNamespace(json_payload=json.dumps({"branches": list(self.rows.values())}))

    async def sync_branches(self, req: Any) -> SyncBranchesResponse:  # noqa: ANN401
        for spec in req.branches:
            self.proofs_sent[spec.name] = spec.merge_proof
            kept = self.rows.get(spec.name, {}).get("own_work", [])
            self.rows[spec.name] = {
                "repo_id": REPO, "name": spec.name, "tip_sha": spec.tip_sha, "status": "active",
                "parent": spec.parent, "own_work": [spec.own_work_sha] if spec.own_work_sha else kept,
                "merge_proof": spec.merge_proof,
            }
        self.merges += [(m.source, m.target, m.kind) for m in req.merges]
        return SyncBranchesResponse(branches_upserted=len(req.branches))


async def _pass(world: _World, graph: _Graph) -> None:
    async def _no_forge(*_a: object, **_k: object) -> list[Any]:
        return []

    with patch.object(mod, "repo_tree", lambda *_a, **_k: (world.clone, "")), \
         patch.object(mod, "_merges_from_forge", _no_forge):
        result = BranchSyncResult()
        written = await mod._write_branches(  # noqa: SLF001
            graph,  # type: ignore[arg-type] — a structural double of the stub methods the sweep uses
            PROJECT, RepoToSync(repo_id=REPO, name="r", default_branch="main"), {}, result, "u-1",
        )
        # Phase two lands the pass, as the activity does: only a landed pass lets the next one
        # count the repository as unchanged, and a quiet pass is a case of its own here.
        if written is not None:
            await mod._settle_merges(graph, PROJECT, written, result)  # type: ignore[arg-type]  # noqa: SLF001


@pytest.mark.asyncio
class TestTwoSweepPassesInOrder:
    """The seam: pass 1 sees the branch ahead and writes the witness; pass 2, after the default was
    fast-forwarded, reads it back from the graph and records the merge — nothing else is told."""

    async def test_the_second_pass_records_the_fast_forward(self, world: _World) -> None:
        graph = _Graph()
        tip = _cut(world, "feat/ff", "f1", "f2")
        _git(world.work, "push", "origin", "feat/ff")
        world.fetch()
        await _pass(world, graph)
        assert graph.rows["feat/ff"]["own_work"] == [tip]
        assert ("feat/ff", "main", MERGE_KIND_FAST_FORWARD) not in graph.merges

        _fast_forward(world, "feat/ff")
        _git(world.work, "push", "origin", "main")
        world.fetch()
        await _pass(world, graph)

        assert ("feat/ff", "main", MERGE_KIND_FAST_FORWARD) in graph.merges

    async def test_a_branch_pushed_with_its_fast_forward_is_called_unproven(self, world: _World) -> None:
        """Never seen ahead, no witness: the merge cannot be proven, and the pass says so."""
        graph = _Graph()
        await _pass(world, graph)
        _cut(world, "feat/late", "g1")
        _fast_forward(world, "feat/late")
        _git(world.work, "push", "origin", "main", "feat/late")
        world.fetch()

        await _pass(world, graph)

        assert graph.rows["feat/late"]["merge_proof"] == "unproven"
        assert ("feat/late", "main", MERGE_KIND_FAST_FORWARD) not in graph.merges

    async def test_a_quiet_pass_still_gives_the_verdict(self, world: _World) -> None:
        """A pass over a repository where nothing moved reads no branch's trunk — and the verdict needs
        only the default's. Without it a release that brings the verdict never gives one on a quiet
        repository, and a witness that arrives from a writer's tree between pushes never settles it."""
        _cut(world, "feat/late", "g1")
        _fast_forward(world, "feat/late")
        _git(world.work, "push", "origin", "main", "feat/late")
        world.fetch()
        graph = _Graph()
        await _pass(world, graph)
        graph.proofs_sent.clear()

        await _pass(world, graph)

        assert graph.proofs_sent.get("feat/late") == "unproven"
