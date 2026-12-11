"""Invariants parent inference must hold on ANY topology, not just recorded ones.

The 743-branch oracle (``test_infer_parent_characterisation``) proves the answers
have not moved on one real repository. It needs a 165 MB mirror, so it is opt-in
and cannot run in CI — and one repository is one shape: 96% of ``big-crm``
branches hang off the default, so a rewrite could break every stacked topology
and still pass it.

This file is the other half: repositories are BUILT here, deterministically, in
shapes chosen to be awkward, and the assertions are properties any correct
implementation must satisfy. They do not encode today's answers, so they survive
a rewrite — and they are the harness a differential test plugs into when one
arrives (feed the same generated repositories to both implementations, compare).

Deliberately small and few: this runs on every CI job, and the machine it was
written on drops its network when the CPU saturates.
"""
from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import build_reachability_index
from ai_council_shared.git_branches.refs import BranchRef, list_branches

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def _git(repo: Path, *args: str) -> str:
    import os
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, env={**os.environ, **_ENV},
    ).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / f"{name}.txt").write_text(name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)


#: (name, cut-from, commits-of-its-own). Order matters: a branch may only be cut
#: from one that already exists. ``main`` is the default and is created first.
Topology = tuple[tuple[str, str, int], ...]

TOPOLOGIES: dict[str, Topology] = {
    # The ordinary shape, and the one the real repository is 96% made of.
    "flat": (("a", "main", 2), ("b", "main", 3), ("c", "main", 1)),
    # A stack: each level cut from the one below.
    "stack": (("a", "main", 2), ("b", "a", 2), ("c", "b", 2)),
    # Siblings sharing a prefix — the shape that produces cycles (see
    # TestTwoSiblingsCanStillStrandEachOther in test_git_branches.py).
    "siblings": (("base", "main", 3), ("x", "base", 2), ("y", "base", 1)),
    # A branch that has not committed anything yet: distance 0 everywhere.
    "empty_branch": (("a", "main", 2), ("fresh", "a", 0)),
    # Two branches at the SAME commit — genuinely ambiguous, must still answer
    # deterministically.
    "twins": (("a", "main", 2), ("twin", "a", 0), ("other", "main", 1)),
    # A deep chain: the parent must be the NEAREST fork, not the default.
    "deep": (("l1", "main", 1), ("l2", "l1", 1), ("l3", "l2", 1), ("l4", "l3", 1)),
}


def _build(repo: Path, topology: Topology) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "root")
    for name, cut_from, commits in topology:
        _git(repo, "checkout", "-q", "-b", name, cut_from)
        for i in range(commits):
            _commit(repo, f"{name}{i}")
    _git(repo, "checkout", "-q", "main")


@pytest.fixture(params=sorted(TOPOLOGIES))
def topology(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[
    tuple[str, Path, list[BranchRef]]
]:
    name = str(request.param)
    repo = tmp_path / name
    _build(repo, TOPOLOGIES[name])
    yield name, repo, []


async def _parents(repo: Path) -> dict[str, str]:
    refs = (await list_branches(repo)).refs
    out: dict[str, str] = {}
    index = await build_reachability_index(repo, refs)
    for ref in refs:
        parent, _ = await infer_parent(
            repo, branch=ref, candidates=refs, default_branch="main", index=index,
        )
        out[ref.name] = parent
    return out


@pytest.mark.asyncio
class TestPropertiesOfEveryAnswer:
    """True for any topology and any correct implementation."""

    async def test_a_parent_is_always_a_branch_that_exists(
        self, topology: tuple[str, Path, list[BranchRef]],
    ) -> None:
        """A parent naming something absent breaks the visibility traversal
        silently — it simply reaches nothing."""
        _, repo, _ = topology
        parents = await _parents(repo)

        dangling = {b: p for b, p in parents.items() if p and p not in parents}

        assert dangling == {}

    async def test_no_branch_is_its_own_parent(
        self, topology: tuple[str, Path, list[BranchRef]],
    ) -> None:
        _, repo, _ = topology
        parents = await _parents(repo)

        assert [b for b, p in parents.items() if p == b] == []

    async def test_the_default_branch_has_no_parent(
        self, topology: tuple[str, Path, list[BranchRef]],
    ) -> None:
        _, repo, _ = topology
        parents = await _parents(repo)

        assert parents["main"] == ""

    async def test_the_answer_is_stable(
        self, topology: tuple[str, Path, list[BranchRef]],
    ) -> None:
        """Ties are common — two branches at one commit produce identical
        merge-bases — so the tie-break must be deterministic rather than
        whichever candidate the iteration happened to reach first."""
        _, repo, _ = topology

        assert await _parents(repo) == await _parents(repo)


@pytest.mark.asyncio
class TestPropertiesOfSpecificShapes:
    async def test_a_stack_points_at_the_level_below(self, tmp_path: Path) -> None:
        """The whole reason inference exists: a stacked branch must reach its
        knowledge through the branch it was cut from, not through the default."""
        repo = tmp_path / "stack"
        _build(repo, TOPOLOGIES["stack"])

        parents = await _parents(repo)

        assert parents["a"] == "main"
        assert parents["b"] == "a"
        assert parents["c"] == "b"

    async def test_a_deep_chain_reaches_the_default(self, tmp_path: Path) -> None:
        """Every chain must terminate at the default, or the branches at the far
        end never see what the default knows."""
        repo = tmp_path / "deep"
        _build(repo, TOPOLOGIES["deep"])
        parents = await _parents(repo)

        node, seen = "l4", []
        while node and node != "main":
            assert node not in seen, f"cycle: {[*seen, node]}"
            seen.append(node)
            node = parents[node]

        assert node == "main"

    async def test_a_branch_with_no_commits_finds_the_one_it_was_cut_from(
        self, tmp_path: Path,
    ) -> None:
        """Distance 0 must NOT disqualify a candidate — a branch created at its
        parent's tip and not yet committed to is the case D2's guard had to be
        narrowed for."""
        repo = tmp_path / "empty_branch"
        _build(repo, TOPOLOGIES["empty_branch"])

        assert (await _parents(repo))["fresh"] == "a"

    async def test_a_flat_repository_hangs_everything_off_the_default(
        self, tmp_path: Path,
    ) -> None:
        """96% of the real repository is this shape."""
        repo = tmp_path / "flat"
        _build(repo, TOPOLOGIES["flat"])
        parents = await _parents(repo)

        assert {parents[b] for b in ("a", "b", "c")} == {"main"}


@pytest.mark.asyncio
class TestEveryChainMustReachTheDefault:
    """The property that is currently FALSE, in three distinct shapes.

    A parent chain that does not terminate at the default branch strands every
    branch on it: reachability walks ``BRANCHED_FROM`` upward, so those branches
    never see what the default knows, and they DO see each other. That is the
    visibility consequence D2 was raised for; D2 closed only the shape where one
    branch CONTAINS the other.

    Found by this harness on 2026-08-04, before any optimisation:

    * ``twins`` / ``empty_branch`` — two branches at the SAME commit, which is
      what every ``git checkout -b`` produces before the first commit. Each is
      at distance 0 from the other and further from the default, so each names
      the other. The most ordinary state a branch can be in.
    * ``siblings`` — two branches that diverged from a shared point and both
      moved on. Measured on ``big-crm``: 11 of 743 branches in four such
      cycles.

    The same-tip shape does NOT appear in the recorded 743-branch snapshot: its
    one same-tip pair happens to sit ON the default's tip, where the tie-break
    rescues it. Absence there is luck, not safety.

    Left failing deliberately, and it stays that way now the defect is FIXED:
    the repair lives where the graph is BUILT
    (``sync_branches.resolve_parent_cycles``, proven in
    ``tests/unit/test_orchestrator/test_parent_cycles.py``), because a chain
    that does not terminate is only detectable once the whole map exists. The
    pairwise ranking is untouched on purpose and still loops here — narrowing it
    to dodge a cycle is exactly what caused D9. These two cases are what pins
    that separation.
    """

    #: The shapes that loop TODAY. Named rather than blanket-xfailed so the
    #: other four are real assertions, and so a fix flips exactly these two.
    LOOPS_TODAY = frozenset({"twins", "empty_branch"})

    async def test_no_chain_loops(
        self, topology: tuple[str, Path, list[BranchRef]],
    ) -> None:
        name, repo, _ = topology
        parents = await _parents(repo)

        broken: list[str] = []
        for start in parents:
            node, seen = start, []
            while node and node != "main":
                if node in seen:
                    broken.append(f"{start}: {' -> '.join([*seen, node])}")
                    break
                seen.append(node)
                node = parents.get(node, "")

        if name in self.LOOPS_TODAY:
            assert broken, (
                f"{name} no longer loops — the graph-build repair has landed. "
                "Remove it from LOOPS_TODAY and delete the xfail in "
                "test_git_branches.py::TestTwoSiblingsCanStillStrandEachOther."
            )
            pytest.xfail(f"known: {broken[0]}")

        assert broken == [], f"{name}: {broken[0]}"
