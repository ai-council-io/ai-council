"""The cycle repair ends at a state it can prove, and pays for it once.

`resolve_parent_cycles` redraws the one wrong edge in a parent chain that loops. Two things were
missing from it, and each is a different kind of wrong.

**It never checked its own result.** One pass over the names, and whatever the last repair left
behind stayed. A repair lands a branch on a parent the map does not contain, and that branch is
stranded exactly as a cycle strands it — checked by nothing, because the walk had already gone
past. Measured live: a graph holding `K3-Notes-widget ↔ demo2` after a sweep that reported
success.

**It paid full price for an answer it already had.** A branch whose RECORDED parent lies outside
the cycle is settled — the docstring says re-inference reproduces that same parent, which is
precisely why re-inferring it is waste. On the cold measurement of 2026-09-16 the repair spent
**4 589 s, 64 % of the pass**, in 1 974 re-inferences over 865 branches, and 4 586 of those
seconds were git processes. The warm pass on `huge-crm` then died inside this step at its 30-minute
budget.

## What convergence means here, precisely

A chain is FINISHED when it reaches the default branch, ends in an empty parent, or loops through
edges that are all FACTS. The third is the world being odd rather than the inference being wrong,
and overwriting a fact to tidy a chain is what this repair must never do.

Anything else is unfinished, and unfinished means another round. Rounds are bounded and the
exhaustion is NAMED: a repair that oscillates must say so rather than run until the activity's
budget kills it, because a budget death is indistinguishable from the work simply being large —
which is the reading that cost this sweep three weeks.
"""

from __future__ import annotations

import logging

import pytest
from orchestrator_service.activities import sync_branches
from orchestrator_service.activities.sync_branches import (
    ParentRepairDidNotConvergeError,
    _chain_is_broken,
    resolve_parent_cycles,
)


def _reinfer_returning(answers: dict[str, str], *, seen: list[tuple[str, frozenset[str]]]):
    """A double that HONOURS the exclusion, because the real one cannot do otherwise.

    `infer_parent` is asked with a candidate list the caller has already narrowed, so it
    physically cannot answer with an excluded branch. A fake that ignores `excluded` lets a test
    assert a repair against an answer production can never produce — and the first cut of this
    file did exactly that, then failed on a scenario that does not exist.
    """

    async def _reinfer(branch: str, excluded: frozenset[str]) -> str:
        seen.append((branch, excluded))
        answer = answers.get(branch, "")
        return "" if answer in excluded else answer

    return _reinfer


def _distance_returning(values: dict[tuple[str, str], int]):
    async def _distance(branch: str, parent: str) -> int:
        return values.get((branch, parent), 1)

    return _distance


async def _resolve(
    parents: dict[str, str],
    *,
    known_before: set[str] | None = None,
    reinfer: dict[str, str] | None = None,
    distances: dict[tuple[str, str], int] | None = None,
    default: str = "main",
    fixed_parents: set[str] | None = None,
    recorded: dict[str, str] | None = None,
    calls: list[tuple[str, frozenset[str]]] | None = None,
) -> tuple[dict[str, str], list[str]]:
    return await resolve_parent_cycles(
        parents,
        default_branch=default,
        known_before=known_before or set(),
        reinfer=_reinfer_returning(reinfer or {}, seen=calls if calls is not None else []),
        distance=_distance_returning(distances or {}),
        fixed_parents=frozenset(fixed_parents or ()),
        recorded_parents=recorded or {},
    )


def _unfinished(parents: dict[str, str], default: str = "main") -> dict[str, list[str]]:
    """Every chain that still does not end anywhere — the postcondition, read off the result."""
    return {
        name: broken
        for name in sorted(parents)
        if name != default and (broken := _chain_is_broken(parents, name, default))
    }


# ---------------------------------------------------------------------------
# The postcondition
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_fixture_is_broken_before_the_repair() -> None:
    """The control. Every assertion below is that nothing is left unfinished, and a fixture that
    starts finished satisfies it without the repair doing anything at all."""
    assert _unfinished({"m": "main", "z": "z"}) == {"z": ["z"]}


@pytest.mark.asyncio
async def test_a_victim_is_never_landed_on_its_own_descendant() -> None:
    """The exclusion is the CYCLE *and the victim's subtree*.

    Landing a branch on something that descends from it closes a new loop — and the single-pass
    version then never looked again, because the walk had gone past. The repair cannot detect
    that after the fact; it has to ask a question whose answer cannot be wrong, which means
    taking the descendants out of the candidate list.
    """
    calls: list[tuple[str, frozenset[str]]] = []

    # `c` hangs off `a`, so `a` must not be told to branch from `c`.
    await _resolve(
        {"a": "b", "b": "a", "c": "a"},
        reinfer={"a": "c", "b": "main"},
        calls=calls,
    )

    for branch, excluded in calls:
        if branch == "a":
            assert "c" in excluded, (
                "re-inferred `a` without excluding `c`, which hangs off it — the answer is then "
                f"free to close a new loop. excluded={sorted(excluded)}"
            )


@pytest.mark.asyncio
async def test_every_chain_ends_somewhere_on_a_mixed_map() -> None:
    """The postcondition over one map holding all four shapes at once: a healthy chain, a pair of
    twins, a three-branch loop, and a chain of facts that must be left alone."""
    fixed, _ = await _resolve(
        {
            "ok": "main",
            "t1": "t2", "t2": "t1",
            "r1": "r2", "r2": "r3", "r3": "r1",
            "task/x": "task/y", "task/y": "task/x",
        },
        fixed_parents={"task/x", "task/y"},
        reinfer={"t1": "main", "t2": "main", "r1": "main", "r2": "main", "r3": "main"},
    )

    unfinished = {
        name: chain for name, chain in _unfinished(fixed).items()
        if not name.startswith("task/")
    }
    assert unfinished == {}, f"chains still ending nowhere: {unfinished}"
    assert fixed["task/x"] == "task/y", "a chain of facts is left exactly as it was"


@pytest.mark.asyncio
async def test_ten_twins_all_end_somewhere() -> None:
    """Ten pairs cut from each other before their first commit — the ordinary state, at scale."""
    parents: dict[str, str] = {}
    reinfer: dict[str, str] = {}
    for i in range(10):
        left, right = f"feat/a{i}", f"feat/b{i}"
        parents[left], parents[right] = right, left
        reinfer[left] = reinfer[right] = "main"

    fixed, repaired = await _resolve(parents, reinfer=reinfer)

    assert _unfinished(fixed) == {}
    assert len(repaired) == 10, f"one edge redrawn per pair, got {len(repaired)}"


@pytest.mark.asyncio
async def test_a_cycle_of_facts_is_finished_rather_than_overwritten() -> None:
    """The third honest ending. A fact is what a workspace task was TOLD it was cut from, and
    replacing one with a guess to tidy a chain is strictly worse than an untidy chain."""
    fixed, repaired = await _resolve(
        {"task/a": "task/b", "task/b": "task/a"},
        fixed_parents={"task/a", "task/b"},
        reinfer={"task/a": "main", "task/b": "main"},
    )

    assert repaired == []
    assert fixed == {"task/a": "task/b", "task/b": "task/a"}


# ---------------------------------------------------------------------------
# The ceiling, and the refusal that carries its own name
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_repair_still_moving_when_the_rounds_run_out_refuses_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ceiling must END the work and NAME what it could not settle.

    **The ceiling is unreachable from realistic inputs, and that is a property rather than a
    gap.** One answer is remembered per (branch, exclusion), so within a call the re-inference is
    a pure function and a round is a deterministic map-to-map step; the ordinary shapes settle in
    one round. So this test LOWERS the ceiling rather than inventing an oscillation production
    cannot produce — asserting against a scenario that does not exist is the error the fake above
    already cost this file once.

    What the ceiling buys is the difference between an error and a timeout. Without it a future
    change that drops the memo, or a repair that starts depending on state, runs until the
    activity's 30-minute budget kills it — and a budget death reads as "the work is large", which
    is the reading that left this sweep failing every hour for three weeks.
    """
    monkeypatch.setattr(sync_branches, "_MAX_REPAIR_ROUNDS", 1)

    async def _lands_outside_the_map(branch: str, _excluded: frozenset[str]) -> str:
        return f"ghost-of-{branch}"

    async def _distance(_branch: str, _parent: str) -> int:
        return 1

    with pytest.raises(ParentRepairDidNotConvergeError) as caught:
        await resolve_parent_cycles(
            {"a": "b", "b": "a"},
            default_branch="main",
            known_before=set(),
            reinfer=_lands_outside_the_map,
            distance=_distance,
        )

    assert "a" in str(caught.value), (
        "the refusal must name the chain it could not settle — an operator reading it has no "
        "other way to find the branches"
    )


@pytest.mark.asyncio
async def test_a_dead_end_the_repair_cannot_improve_stops_quietly() -> None:
    """The control for the refusal above, and the live case it must NOT fail on.

    A chain can end in a name this map does not hold — a parent recorded for a branch the sweep is
    no longer writing. The repair redraws it once and has nothing further to offer. Refusing the
    whole repository over that is the cure being worse than the disease: measured on the first cut
    of this change, which failed 17 sweep tests by raising on exactly this state.
    """

    async def _lands_outside_the_map(branch: str, _excluded: frozenset[str]) -> str:
        return f"ghost-of-{branch}"

    async def _distance(_branch: str, _parent: str) -> int:
        return 1

    fixed, repaired = await resolve_parent_cycles(
        {"a": "b", "b": "a"},
        default_branch="main",
        known_before=set(),
        reinfer=_lands_outside_the_map,
        distance=_distance,
    )

    assert repaired, "the repair still redrew the edge it could redraw"
    assert fixed["a"].startswith("ghost-of-") or fixed["b"].startswith("ghost-of-")


@pytest.mark.asyncio
async def test_a_settled_victim_takes_its_recorded_parent_without_asking_git() -> None:
    """The 64 % — measured, not reasoned.

    A branch whose recorded parent already lies outside the cycle is the edge the LAST repair
    drew; re-inferring it reproduces that same parent, which the docstring has always said. So
    the re-inference is pure cost: on the cold pass, 1 974 of them over 865 branches.
    """
    calls: list[tuple[str, frozenset[str]]] = []

    fixed, repaired = await _resolve(
        {"a": "b", "b": "a"},
        recorded={"a": "main"},
        reinfer={"a": "main", "b": "main"},
        calls=calls,
    )

    assert fixed["a"] == "main"
    assert repaired == ["a"]
    assert calls == [], (
        f"asked git {len(calls)} time(s) for an answer the graph already held. This is the step "
        f"that spent 64 % of a cold pass and killed the warm one at its budget"
    )


@pytest.mark.asyncio
async def test_the_ranking_asks_each_candidate_once() -> None:
    """When neither fact decides, the members are ranked — and a member must not be re-inferred
    once for the ranking and again for the repair."""
    calls: list[tuple[str, frozenset[str]]] = []

    await _resolve(
        {"a": "b", "b": "a"},
        reinfer={"a": "main", "b": "main"},
        distances={("a", "main"): 1, ("b", "main"): 9},
        calls=calls,
    )

    asked = [name for name, _ in calls]
    assert len(asked) == len(set(asked)), (
        f"re-inferred the same branch twice in one repair: {asked}. The ranking's answer IS the "
        f"repair's answer — asking again buys nothing and costs a git walk"
    )


# ---------------------------------------------------------------------------
# Idempotence, and a warning that means something
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_second_pass_over_its_own_result_changes_nothing_and_says_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`repair(raw, recorded=repair(raw))` — the shape a live sweep runs every hour.

    A warning on every pass is a warning about nothing: the repair is expected to re-derive the
    same cycle from the same git, and saying so hourly trains the reader to skip it. The signal
    worth having is a repair whose answer DIFFERS from what the graph holds.
    """
    raw = {"a": "b", "b": "a", "c": "main"}
    answers = {"a": "main", "b": "main"}

    first, _ = await _resolve(raw, reinfer=answers)

    # The first pass legitimately warns, and caplog collects for the whole test — reading its
    # records without clearing would attribute that line to the second pass.
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        second, repaired = await _resolve(dict(raw), reinfer=answers, recorded=first)

    assert second == first
    assert repaired == ["a"], "the same edge is redrawn, landing in the same place"
    assert not [r for r in caplog.records if "repaired" in r.getMessage()], (
        "the hourly sweep warned about a repair that changed nothing — a line that fires every "
        "pass is one the reader learns to skip, and then misses the pass that mattered"
    )


@pytest.mark.asyncio
async def test_a_repair_that_moves_an_edge_still_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The control for the silence above: a repair that DIFFERS from the graph must be heard."""
    with caplog.at_level(logging.WARNING):
        await _resolve(
            {"a": "b", "b": "a"},
            reinfer={"a": "main", "b": "main"},
            recorded={"a": "somewhere-else", "b": "a"},
        )

    assert [r for r in caplog.records if "repaired" in r.getMessage()]
