"""The reachability index is an object the sweep builds once and hands to every question.

It used to be a single-slot module global keyed on the exact tip set. The sweep's primary
inference and its cycle repair ask about DIFFERENT candidate sets — the repair leaves the
cycle's members out — so the two thrashed the one slot: every repair question rebuilt the
graph read, and the primary loop's next question rebuilt it back. The index now covers every
branch tip of the repository, is built once per repository per sweep, and a narrower
candidate set is a MASK over it rather than a new read.

Three things are pinned here, each against a real repository because the answers belong to
git:

* the index is built from the BRANCH tips fed on stdin, not from ``--all``, and that changes
  no answer the index gives — a tag on a commit no branch reaches, and an annotated tag,
  included (the equivalence argument is in ``build_reachability_index``; this is its check);
* the distance floor is computed FROM the index, with no git process, and equals what
  ``git rev-list --count <tip> --not <candidates>`` answers on every shape the inference
  tests build — measured on prod (huge-crm, 2 590 branches) at 0.26 s a floor, eleven minutes a
  pass, the largest single cost of the sweep;
* a build that fails says WHY, so the sweep can report a pass that ran without its index
  instead of silently taking the per-pair road.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import (
    ReachabilityIndex,
    _distance_floor,
    _index_from_graph,
    build_reachability_index,
)
from ai_council_shared.git_branches.refs import BranchRef, list_branches
from ai_council_shared.git_branches.runner import spawn_git

from tests.git_branches_modules import patch_everywhere
from tests.unit.test_shared.test_infer_parent_bounds import SHAPES
from tests.unit.test_shared.test_infer_parent_properties import TOPOLOGIES, _build

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, input=stdin,
        env={**os.environ, **_ENV},
    ).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / f"{name}.txt").write_text(name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)


def _repo_with_tags(repo: Path) -> None:
    """Branches, plus history that only TAGS reach — the part ``--all`` walks and stdin does not.

    * ``orphan-light`` — a lightweight tag on a commit whose branch was deleted;
    * ``orphan-annotated`` — an ANNOTATED tag (a tag object, not a commit) on another such
      commit, built on top of a branch commit so it has a parent the branches do reach;
    * ``release`` — an annotated tag on a commit a branch still holds.
    """
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "root")
    _git(repo, "checkout", "-q", "-b", "feat", "main")
    _commit(repo, "feat0")
    _git(repo, "tag", "-a", "release", "-m", "release")
    _git(repo, "checkout", "-q", "-b", "scratch", "main")
    _commit(repo, "scratch0")
    _git(repo, "tag", "orphan-light")
    _git(repo, "checkout", "-q", "-b", "scratch2", "feat")
    _commit(repo, "scratch1")
    _git(repo, "tag", "-a", "orphan-annotated", "-m", "orphan")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "main1")
    _git(repo, "branch", "-D", "scratch", "scratch2")


@pytest.mark.asyncio
class TestBranchTipsReadTheSameGraphAsAll:
    async def test_tags_outside_every_branch_change_no_answer(self, tmp_path: Path) -> None:
        repo = tmp_path / "tagged"
        _repo_with_tags(repo)
        refs = (await list_branches(repo)).refs
        tips = sorted({r.tip_sha for r in refs})

        built = await build_reachability_index(repo, refs)
        assert built.available, built.unavailable_reason

        every_ref = _git(repo, "rev-list", "--topo-order", "--parents", "--all")
        from_all = _index_from_graph(
            every_ref.splitlines(), tips,
        )
        branch_tips_only = _git(
            repo, "rev-list", "--topo-order", "--parents", "--stdin",
            stdin="\n".join(tips) + "\n",
        )

        # The control first: `--all` really did walk commits the branches never reach,
        # or the comparison below would hold for a repository with no tags at all.
        assert len(every_ref.splitlines()) > len(branch_tips_only.splitlines())

        assert built.bit_of == from_all.bit_of
        assert built.groups == from_all.groups
        assert built.reach_of_tip == from_all.reach_of_tip


def _bounding_sets(branch: BranchRef, refs: list[BranchRef]) -> list[list[BranchRef]]:
    """Every other branch, each single other branch, and every-other-but-one.

    Different masks over one index — what the sweep's primary loop and its cycle repair
    each ask — rather than one convenient set.
    """
    others = [r for r in refs if r.name != branch.name]
    sets = [others]
    sets += [[o] for o in others]
    sets += [[o for o in others if o.name != left_out.name] for left_out in others]
    return [s for s in sets if s]


async def _assert_floors_agree(repo: Path) -> None:
    refs = (await list_branches(repo)).refs
    index = await build_reachability_index(repo, refs)
    assert index.available, index.unavailable_reason
    git_only = ReachabilityIndex.unavailable("the git floor, for comparison")
    compared = 0
    for branch in refs:
        for bounding in _bounding_sets(branch, refs):
            tips = [c.tip_sha for c in bounding]
            from_index = await _distance_floor(
                repo, branch.tip_sha, tips, index=index,
            )
            from_git = await _distance_floor(
                repo, branch.tip_sha, tips, index=git_only,
            )
            assert from_git is not None
            assert from_index == from_git, (
                f"{branch.name} against {[c.name for c in bounding]}: index says "
                f"{from_index}, git says {from_git}"
            )
            compared += 1
    assert compared, "no floor was compared — the repository built no branches"


@pytest.mark.asyncio
@pytest.mark.parametrize("topology", sorted(TOPOLOGIES))
async def test_the_floor_from_the_index_is_the_git_floor_on_every_topology(
    topology: str, tmp_path: Path,
) -> None:
    repo = tmp_path / topology
    _build(repo, TOPOLOGIES[topology])
    await _assert_floors_agree(repo)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SHAPES))
async def test_the_floor_from_the_index_is_the_git_floor_on_every_shape(
    shape: str, tmp_path: Path,
) -> None:
    """Includes criss-cross and a branch that absorbed a sibling — the shapes where a
    union of reach sets and a single merge-base stop agreeing."""
    repo = tmp_path / shape
    SHAPES[shape](repo)
    await _assert_floors_agree(repo)


@pytest.mark.asyncio
class TestFloorsCostNoGitProcess:
    async def test_inference_with_an_index_never_asks_git_for_a_floor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "stack"
        _build(repo, TOPOLOGIES["stack"])
        for i in range(4):
            _git(repo, "checkout", "-q", "-b", f"noise{i}", "main")
            _commit(repo, f"noise{i}")
        _git(repo, "checkout", "-q", "main")
        refs = (await list_branches(repo)).refs
        index = await build_reachability_index(repo, refs)
        assert index.available, index.unavailable_reason

        spawned: list[tuple[str, ...]] = []
        real = spawn_git

        async def _counting(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            spawned.append(args)
            return await real(*args, **kwargs)

        patch_everywhere(monkeypatch, "spawn_git", _counting)

        async def _floors(with_index: ReachabilityIndex) -> int:
            spawned.clear()
            for ref in refs:
                await infer_parent(
                    repo, branch=ref, candidates=refs, default_branch="main",
                    index=with_index,
                )
            return sum(1 for args in spawned if "--not" in args)

        assert await _floors(index) == 0
        # The control: the same questions WITHOUT the index do ask git for floors, so the
        # counter above can see one when it happens.
        assert await _floors(ReachabilityIndex.unavailable("control")) >= len(refs) - 1

    async def test_a_graph_read_happens_only_where_the_index_is_built(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "flat"
        _build(repo, TOPOLOGIES["flat"])
        refs = (await list_branches(repo)).refs
        index = await build_reachability_index(repo, refs)

        reads: list[tuple[str, ...]] = []
        real = spawn_git

        async def _counting(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            if "--parents" in args:
                reads.append(args)
            return await real(*args, **kwargs)

        patch_everywhere(monkeypatch, "spawn_git", _counting)
        for ref in refs:
            await infer_parent(
                repo, branch=ref, candidates=[r for r in refs if r.name != "a"],
                default_branch="main", index=index,
            )

        assert reads == [], "a narrower candidate set rebuilt the graph read"


@pytest.mark.asyncio
class TestAFailedBuildSaysWhy:
    async def test_an_unreadable_repository(self, tmp_path: Path) -> None:
        index = await build_reachability_index(
            tmp_path / "nope", [BranchRef("main", "a" * 40)],
        )

        assert not index.available
        assert "rev-list" in index.unavailable_reason

    async def test_a_build_past_its_budget(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "slow"
        _build(repo, TOPOLOGIES["flat"])
        refs = (await list_branches(repo)).refs

        async def _hangs(*_args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            return await asyncio.create_subprocess_exec(
                "sleep", "30",
                stdin=kwargs.get("stdin"), stdout=kwargs.get("stdout"),
                stderr=kwargs.get("stderr"),
            )

        patch_everywhere(monkeypatch, "spawn_git", _hangs)
        patch_everywhere(monkeypatch, "REACHABILITY_INDEX_TIMEOUT_SECONDS", 0.2)

        index = await build_reachability_index(repo, refs)

        assert not index.available
        assert "timed out" in index.unavailable_reason
        assert "0.2" in index.unavailable_reason

    async def test_an_unavailable_index_still_answers_through_git(
        self, tmp_path: Path,
    ) -> None:
        """A missing index costs time, never an answer."""
        repo = tmp_path / "stack"
        _build(repo, TOPOLOGIES["stack"])
        refs = (await list_branches(repo)).refs
        index = await build_reachability_index(repo, refs)
        without = ReachabilityIndex.unavailable("control")

        for ref in refs:
            fast = await infer_parent(
                repo, branch=ref, candidates=refs, default_branch="main", index=index,
            )
            slow = await infer_parent(
                repo, branch=ref, candidates=refs, default_branch="main", index=without,
            )
            assert fast == slow, ref.name
