"""A parent chain must end at the default branch, or knowledge goes both ways.

Git records nothing about where a branch was cut from, so the parent is
inferred: "the branch whose history joins mine latest". Asked about one branch
at a time that rule is honest. Asked about two branches sitting on the SAME
commit it answers symmetrically, and symmetry is a cycle.

``git checkout -b fresh a`` with no commit yet leaves two names on one commit.
Then ``fresh`` is nought commits from ``a`` and two from ``main`` — parent ``a``,
correct. And ``a`` is nought commits from ``fresh`` and two from ``main`` —
parent ``fresh``, wrong. Neither reaches ``main``.

Measured on a real graph, the cost is two failures at once, not one:

    reader on main   -> ['how deployment works']
    reader on a      -> ['SECRET on fresh, never merged into a', 'written on a']

``a`` lost the default branch's knowledge entirely, and gained a note from a
branch that was never merged into it. The second is the direction ADR-061 calls
the worst.

On the 743-branch repository the same defect appears in its other shape — two
branches that diverged from a shared point and both moved on — putting 11
branches into four cycles.

## Why the repair lives here and not in the ranking

Each pairwise answer is correct in isolation; only the assembled map is wrong.
Narrowing the ranking to dodge a cycle is exactly what caused D9 — excluding a
candidate to break one cycle sent the inference into an unrelated sibling and
leaked its knowledge. So the ranking is untouched and the map is repaired after
the fact.

## Which edge of a cycle is the wrong one

Council knows something git does not: which branches existed at the previous
sweep. **A branch cannot have been cut from one that did not exist yet**, so an
edge from a known branch to a new one is provably backwards, and that is the one
to redraw. Between two branches of the same age the fact runs out, and the
tie-break is: whichever lands nearer when re-inferred outside the cycle, then
alphabetical — deterministic, so the same repository always repairs the same way.

Re-inference EXCLUDES the cycle rather than pointing at the default: a cycle
deep in a stack must land back on its own base, or the repair would cost the
branch its real parent's knowledge to save the default's.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import BranchSpec
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import build_reachability_index
from ai_council_shared.git_branches.refs import BranchRef, list_branches
from orchestrator_service.activities.sync_branches import (
    RepoToSync,
    _repair_parent_chains,
    resolve_parent_cycles,
)


def _reinfer_returning(table: dict[str, str]) -> Callable[..., Awaitable[str]]:
    """Re-inference that answers from a table, ignoring the exclusions."""

    async def _fn(branch: str, _excluded: frozenset[str]) -> str:
        return table.get(branch, "")

    return _fn


def _distance_returning(
    table: dict[tuple[str, str], int],
) -> Callable[..., Awaitable[int]]:
    async def _fn(branch: str, parent: str) -> int:
        return table.get((branch, parent), 0)

    return _fn


async def _resolve(
    parents: dict[str, str],
    *,
    known_before: set[str] | None = None,
    reinfer: dict[str, str] | None = None,
    distances: dict[tuple[str, str], int] | None = None,
    default: str = "main",
    fixed_parents: set[str] | None = None,
    recorded: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    return await resolve_parent_cycles(
        parents,
        default_branch=default,
        known_before=known_before or set(),
        reinfer=_reinfer_returning(reinfer or {}),
        distance=_distance_returning(distances or {}),
        fixed_parents=frozenset(fixed_parents or ()),
        recorded_parents=recorded or {},
    )


@pytest.mark.asyncio
class TestTheAgeFactDecides:
    async def test_the_older_branch_is_the_one_redrawn(self) -> None:
        """``a`` existed last sweep, ``fresh`` did not. ``a`` cannot be a child
        of a branch that did not exist, so ITS edge is the wrong one."""
        fixed, repaired = await _resolve(
            {"main": "", "a": "fresh", "fresh": "a"},
            known_before={"main", "a"},
            reinfer={"a": "main"},
        )

        assert fixed == {"main": "", "a": "main", "fresh": "a"}
        assert repaired == ["a"]

    async def test_the_newer_branch_keeps_its_parent(self) -> None:
        """The asymmetry is the whole point: the NEW branch inherits from the
        old one, never the other way round."""
        fixed, _ = await _resolve(
            {"main": "", "a": "fresh", "fresh": "a"},
            known_before={"main", "a"},
            reinfer={"a": "main"},
        )

        assert fixed["fresh"] == "a"

    async def test_it_works_whichever_way_the_names_sort(self) -> None:
        """Alphabet must not decide when the age fact can. Here the NEW branch
        sorts first, so a name-only rule would redraw the wrong edge."""
        fixed, repaired = await _resolve(
            {"main": "", "zulu": "alpha", "alpha": "zulu"},
            known_before={"main", "zulu"},
            reinfer={"zulu": "main"},
        )

        assert repaired == ["zulu"]
        assert fixed["alpha"] == "zulu"


@pytest.mark.asyncio
class TestWhenBothAreTheSameAge:
    async def test_the_nearer_one_is_redrawn(self) -> None:
        """Both long-lived — the real repository's ``demo``/``demo-sso`` shape.
        The branch that lands nearer outside the cycle is the one that really
        hangs off something else."""
        fixed, repaired = await _resolve(
            {"main": "", "demo": "demo-sso", "demo-sso": "demo"},
            known_before={"main", "demo", "demo-sso"},
            reinfer={"demo": "main", "demo-sso": "main"},
            distances={("demo", "main"): 38, ("demo-sso", "main"): 4},
        )

        assert repaired == ["demo-sso"]
        assert fixed == {"main": "", "demo": "demo-sso", "demo-sso": "main"}

    async def test_a_tie_breaks_alphabetically(self) -> None:
        """Two branches on one commit are genuinely indistinguishable. A stable
        answer beats a coin toss: the same repository must repair the same way
        every sweep, or the graph churns."""
        fixed, repaired = await _resolve(
            {"main": "", "beta": "alpha", "alpha": "beta"},
            known_before={"main", "alpha", "beta"},
            reinfer={"alpha": "main", "beta": "main"},
            distances={("alpha", "main"): 2, ("beta", "main"): 2},
        )

        assert repaired == ["alpha"]
        assert fixed["beta"] == "alpha"


@pytest.mark.asyncio
class TestTheRepairKeepsTheRealParent:
    async def test_a_cycle_inside_a_stack_lands_on_its_base(self) -> None:
        """``base`` is cut from main; ``x`` and ``y`` are cut from ``base`` and
        adopt each other. Re-pointing at the DEFAULT would cost them base's
        knowledge to save main's — so re-inference excludes the cycle and lets
        the ordinary rule find ``base``."""
        fixed, repaired = await _resolve(
            {"main": "", "base": "main", "x": "y", "y": "x"},
            known_before={"main", "base", "x", "y"},
            reinfer={"x": "base", "y": "base"},
            distances={("x", "base"): 2, ("y", "base"): 1},
        )

        assert repaired == ["y"]
        assert fixed == {"main": "", "base": "main", "x": "y", "y": "base"}

    async def test_the_cycle_is_what_gets_excluded(self) -> None:
        """The exclusion set handed to re-inference must be exactly the cycle —
        excluding more would discard legitimate parents, less would let the
        same cycle re-form."""
        seen: list[frozenset[str]] = []

        async def _reinfer(_branch: str, excluded: frozenset[str]) -> str:
            seen.append(excluded)
            return "main"

        await resolve_parent_cycles(
            {"main": "", "base": "main", "x": "y", "y": "x"},
            default_branch="main",
            known_before={"main", "base", "x", "y"},
            reinfer=_reinfer,
            distance=_distance_returning({}),
        )

        assert seen and all(s == frozenset({"x", "y"}) for s in seen)


@pytest.mark.asyncio
class TestWhatMustNotBeTouched:
    async def test_a_healthy_map_is_returned_unchanged(self) -> None:
        healthy = {"main": "", "a": "main", "b": "a", "c": "b"}

        fixed, repaired = await _resolve(healthy, known_before=set(healthy))

        assert fixed == healthy
        assert repaired == []

    async def test_a_healthy_map_asks_git_nothing(self) -> None:
        """The repair runs on every sweep of every project. A map with no cycle
        must cost one walk over a dict and not a single subprocess."""
        calls: list[str] = []

        async def _reinfer(branch: str, _excluded: frozenset[str]) -> str:
            calls.append(branch)
            return ""

        await resolve_parent_cycles(
            {"main": "", "a": "main", "b": "a"},
            default_branch="main", known_before={"main", "a", "b"},
            reinfer=_reinfer, distance=_distance_returning({}),
        )

        assert calls == []

    async def test_the_default_branch_is_never_redrawn(self) -> None:
        """It has no parent by definition; giving it one would strand everyone."""
        fixed, repaired = await _resolve(
            {"main": "", "a": "main"}, known_before={"main", "a"},
        )

        assert fixed["main"] == ""
        assert repaired == []


@pytest.mark.asyncio
class TestHarderShapes:
    async def test_a_three_branch_cycle_is_broken(self) -> None:
        fixed, repaired = await _resolve(
            {"main": "", "a": "b", "b": "c", "c": "a"},
            known_before={"main", "a", "b", "c"},
            reinfer={"a": "main", "b": "main", "c": "main"},
            distances={("a", "main"): 9, ("b", "main"): 3, ("c", "main"): 7},
        )

        assert repaired == ["b"]
        assert _terminates(fixed, "main")

    async def test_two_independent_cycles_are_both_broken(self) -> None:
        fixed, repaired = await _resolve(
            {"main": "", "a": "b", "b": "a", "x": "y", "y": "x"},
            known_before={"main", "a", "b", "x", "y"},
            reinfer={"a": "main", "b": "main", "x": "main", "y": "main"},
        )

        assert sorted(repaired) == ["a", "x"]
        assert _terminates(fixed, "main")

    async def test_a_parent_that_does_not_exist_is_repaired(self) -> None:
        """A dead end strands its chain exactly like a cycle does — the branch
        was deleted between the inference and the write, or the name is stale."""
        fixed, repaired = await _resolve(
            {"main": "", "a": "vanished"},
            known_before={"main", "a"},
            reinfer={"a": "main"},
        )

        assert fixed["a"] == "main"
        assert repaired == ["a"]

    async def test_a_branch_that_cannot_be_reinferred_is_cut_loose(self) -> None:
        """Re-inference may find nothing — every candidate was in the cycle. An
        empty parent is honest and terminates; leaving the cycle would not."""
        fixed, _ = await _resolve(
            {"main": "", "a": "b", "b": "a"},
            known_before={"main", "a", "b"},
            reinfer={},
        )

        assert _terminates(fixed, "main")

    async def test_the_answer_does_not_depend_on_dict_order(self) -> None:
        forward = {"main": "", "a": "b", "b": "a"}
        backward = {"b": "a", "a": "b", "main": ""}
        args = {
            "known_before": {"main", "a", "b"},
            "reinfer": {"a": "main", "b": "main"},
        }

        first, _ = await _resolve(forward, **args)  # type: ignore[arg-type]
        second, _ = await _resolve(backward, **args)  # type: ignore[arg-type]

        assert first == second


def _terminates(parents: dict[str, str], default: str) -> bool:
    """Every chain reaches the default (or an honest empty parent)."""
    for start in parents:
        node, seen = start, set()
        while node and node != default:
            if node in seen or node not in parents:
                return False
            seen.add(node)
            node = parents[node]
    return True


@pytest.mark.asyncio
class TestAgainstRealGit:
    """The repair over a real repository, driven the way the sweep drives it.

    The pure tests above pin the decision; this one pins that the adapter asks
    git the right questions. It builds the exact shape a person produces with
    ``git checkout -b fresh a`` before the first commit — two names on one
    commit — and requires the assembled map to terminate.

    ``infer_parent`` on its own still loops here, deliberately: the ranking is
    untouched and each of its answers is right in isolation. That is why the
    three ``xfail`` cases in ``test_git_branches.py`` and
    ``test_infer_parent_properties.py`` stay red — they exercise the ranking,
    not the map.
    """

    async def test_a_branch_cut_without_a_commit_no_longer_strands_its_parent(
        self, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "r"
        _init(repo)
        _commit(repo, "root")
        _run(repo, "checkout", "-q", "-b", "a", "main")
        _commit(repo, "a1")
        _commit(repo, "a2")
        # The whole defect in one command: a second name on the same commit.
        _run(repo, "checkout", "-q", "-b", "fresh", "a")
        _run(repo, "checkout", "-q", "main")

        refs = (await list_branches(repo)).refs
        specs = await _specs_for(repo, refs, default="main")
        assert _cycle_members({s.name: s.parent for s in specs}, "main"), (
            "the shape did not reproduce — the test proves nothing"
        )

        await _repair_parent_chains(
            specs, repo, refs,
            RepoToSync(name="r", repo_id="r1", default_branch="main"),
            known_before={"main", "a"},
            index=await build_reachability_index(repo, refs),
        )

        parents = {s.name: s.parent for s in specs}
        assert parents == {"main": "", "a": "main", "fresh": "a"}
        assert _terminates(parents, "main")

    async def test_twelve_twins_in_one_repository_all_terminate(
        self, tmp_path: Path,
    ) -> None:
        """The shape at the scale a real repository carries it.

        One pair is a unit test; twelve is the state of a repository where people branch before
        committing, and it is where a repair that settles one cycle by breaking another shows up.
        Twelve, because the live 743-branch repository held four such loops over eleven branches
        and the plan for this block asked for more than that in one map.
        """
        repo = tmp_path / "r"
        _init(repo)
        _commit(repo, "root")
        for i in range(12):
            _run(repo, "checkout", "-q", "-b", f"feat/a{i}", "main")
            _commit(repo, f"a{i}")
            # The whole defect in one command, twelve times over: a second name on one commit.
            _run(repo, "checkout", "-q", "-b", f"feat/b{i}", f"feat/a{i}")
        _run(repo, "checkout", "-q", "main")

        refs = (await list_branches(repo)).refs
        specs = await _specs_for(repo, refs, default="main")
        assert _cycle_members({s.name: s.parent for s in specs}, "main"), (
            "the shape did not reproduce — the test proves nothing"
        )

        await _repair_parent_chains(
            specs, repo, refs,
            RepoToSync(name="r", repo_id="r1", default_branch="main"),
            known_before={"main", *(f"feat/a{i}" for i in range(12))},
            index=await build_reachability_index(repo, refs),
        )

        parents = {s.name: s.parent for s in specs}
        assert _terminates(parents, "main"), (
            f"chains still loop after the repair: {_cycle_members(parents, 'main')}"
        )
        for i in range(12):
            assert parents[f"feat/b{i}"] == f"feat/a{i}", (
                "the newer twin keeps its parent; the older one is the edge redrawn"
            )

    async def test_a_healthy_repository_is_left_alone(
        self, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "r"
        _init(repo)
        _commit(repo, "root")
        for name, cut_from in (("a", "main"), ("b", "a")):
            _run(repo, "checkout", "-q", "-b", name, cut_from)
            _commit(repo, f"{name}1")
        _run(repo, "checkout", "-q", "main")

        refs = (await list_branches(repo)).refs
        specs = await _specs_for(repo, refs, default="main")
        before = {s.name: s.parent for s in specs}

        await _repair_parent_chains(
            specs, repo, refs,
            RepoToSync(name="r", repo_id="r1", default_branch="main"),
            known_before={"main", "a", "b"},
            index=await build_reachability_index(repo, refs),
        )

        assert {s.name: s.parent for s in specs} == before
        assert before == {"main": "", "a": "main", "b": "a"}


def _run(repo: Path, *args: str) -> str:
    import os
    import subprocess
    env = {
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, env={**os.environ, **env},
    ).stdout.strip()


def _init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run(repo, "init", "-q", "-b", "main")


def _commit(repo: Path, name: str) -> None:
    (repo / f"{name}.txt").write_text(name)
    _run(repo, "add", "-A")
    _run(repo, "commit", "-qm", name)


async def _specs_for(
    repo: Path, refs: list[BranchRef], *, default: str,
) -> list[BranchSpec]:
    """The spec list exactly as ``_sync_one`` builds it, before the repair."""
    specs: list[BranchSpec] = []
    index = await build_reachability_index(repo, refs)
    for ref in refs:
        parent, inferred = await infer_parent(
            repo, branch=ref, candidates=refs, default_branch=default, index=index,
        )
        specs.append(BranchSpec(
            name=ref.name, tip_sha=ref.tip_sha,
            status="active", parent=parent, parent_inferred=inferred,
            is_default=ref.name == default,
        ))
    return specs


def _cycle_members(parents: dict[str, str], default: str) -> list[str]:
    return [b for b in parents if not _terminates({b: parents[b], **parents}, default)]


@pytest.mark.asyncio
class TestAFactIsNeverOverwritten:
    """A parent Council was TOLD outranks any repair.

    A workspace task carries the branch it was cut from (ADR-061 §7), and that
    is a fact, not a guess. Replacing it to tidy a chain is strictly worse than
    leaving the chain untidy: the tidy answer would be invented, the untidy one
    is true.

    This is not hypothetical — the first version of the repair clobbered exactly
    those parents, and four existing task-parent tests caught it.
    """

    async def test_the_fact_survives_and_the_guess_is_redrawn(self) -> None:
        fixed, repaired = await _resolve(
            {"main": "", "task": "guess", "guess": "task"},
            known_before={"main", "task", "guess"},
            reinfer={"guess": "main", "task": "main"},
            fixed_parents={"task"},
        )

        assert fixed["task"] == "guess"
        assert repaired == ["guess"]

    async def test_a_cycle_made_only_of_facts_is_left_alone(self) -> None:
        """Both edges are recorded truths. Nothing here is ours to correct —
        report it and leave the world as it is."""
        told = {"main": "", "a": "b", "b": "a"}

        fixed, repaired = await _resolve(
            told,
            known_before={"main", "a", "b"},
            reinfer={"a": "main", "b": "main"},
            fixed_parents={"a", "b"},
        )

        assert fixed == told
        assert repaired == []

    async def test_a_fact_is_not_chosen_even_when_the_age_rule_points_at_it(
        self,
    ) -> None:
        """The age fact says ``old``'s edge is backwards, but ``old``'s parent
        was given to us. The rule yields to the record."""
        fixed, repaired = await _resolve(
            {"main": "", "old": "new", "new": "old"},
            known_before={"main", "old"},
            reinfer={"new": "main", "old": "main"},
            fixed_parents={"old"},
        )

        assert fixed["old"] == "new"
        assert repaired == ["new"]


@pytest.mark.asyncio
class TestTheRepairIsAFixedPoint:
    """Sweeping twice must not move the graph.

    The inference runs from scratch on EVERY sweep, so the same cycle is
    re-derived every time and the repair is asked the same question again. If
    the answer depends on anything that changed in between, the graph
    oscillates — and a branch's readers gain and lose the default's knowledge on
    alternate sweeps.

    That is not hypothetical: the first version keyed the decision on "which
    branches existed at the previous sweep", which discriminates on the sweep a
    branch APPEARS and never again. Live on ``git_test``, ``feat/rewind`` and
    ``feat/offshoot`` swapped parents between two consecutive sweeps.

    The fix is to prefer the member whose RECORDED parent already lies outside
    the cycle: that is the edge the last repair drew, and redrawing it lands in
    the same place. The age fact stays as the tie-break for the first sweep,
    when nothing is recorded yet.
    """

    async def test_a_second_sweep_changes_nothing(self) -> None:
        inferred = {"main": "", "old": "new", "new": "old"}
        landing = {"old": "main", "new": "main"}

        first, _ = await _resolve(
            inferred, known_before={"main", "old"}, reinfer=landing,
        )
        # The graph now holds `first`. The next sweep re-derives the SAME cycle
        # from git and asks again — this time with both branches known.
        second, repaired = await _resolve(
            inferred,
            known_before={"main", "old", "new"},
            reinfer=landing,
            recorded=first,
        )

        assert second == first
        assert repaired == ["old"]

    async def test_it_stays_put_over_many_sweeps(self) -> None:
        inferred = {"main": "", "old": "new", "new": "old"}
        landing = {"old": "main", "new": "main"}
        known = {"main", "old"}
        current, _ = await _resolve(inferred, known_before=known, reinfer=landing)

        for _ in range(5):
            known = {"main", "old", "new"}
            current, _ = await _resolve(
                inferred, known_before=known, reinfer=landing, recorded=current,
            )

        assert current == {"main": "", "old": "main", "new": "old"}

    async def test_the_record_outranks_the_alphabet(self) -> None:
        """Without the record, the name would pick ``alpha``; the record says
        ``zulu`` is the one already pointing outside, so ``zulu`` it stays."""
        second, repaired = await _resolve(
            {"main": "", "zulu": "alpha", "alpha": "zulu"},
            known_before={"main", "zulu", "alpha"},
            reinfer={"zulu": "main", "alpha": "main"},
            recorded={"main": "", "zulu": "main", "alpha": "zulu"},
        )

        assert repaired == ["zulu"]
        assert second == {"main": "", "zulu": "main", "alpha": "zulu"}

    async def test_a_stale_record_does_not_freeze_a_real_change(self) -> None:
        """The record only breaks TIES inside a cycle. A branch whose recorded
        parent is inside the cycle carries no vote, so a genuinely new shape is
        still repaired on its own merits."""
        fixed, repaired = await _resolve(
            {"main": "", "a": "b", "b": "a"},
            known_before={"main", "a", "b"},
            reinfer={"a": "main", "b": "main"},
            recorded={"main": "", "a": "b", "b": "a"},
            distances={("a", "main"): 9, ("b", "main"): 2},
        )

        assert repaired == ["b"]
        assert _terminates(fixed, "main")
