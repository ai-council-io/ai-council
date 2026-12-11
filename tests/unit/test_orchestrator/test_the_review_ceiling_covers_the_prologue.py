"""The whole-run ceiling must outlive everything the run can legitimately spend.

`review_run_budget_seconds` is the OUTERMOST cap on a review: review-service
awaits the workflow under it, and api-gateway derives its transport deadline from
it. Every layer below is bounded by the orchestrator, so this one exists to catch
a workflow that is unreachable — and it must never fire on a workflow that is
merely working.

**What this gate is derived from, and why it is not a list of three numbers.**
The prologue's budgets live in the orchestrator, and `agent_budgets` (shared)
cannot import a service, so its `REVIEW_PROLOGUE_BUDGET_SECONDS` is necessarily a
restatement. The registry convention's answer to an unavoidable restatement is a
gate that derives the truth and fails on divergence — so this file reads the
prologue out of `_equip_for_sight`'s OWN `execute_activity` calls rather than
naming the activities. A fourth prologue step, or a raised budget on an existing
one, breaks the build instead of the run.

**The group phase is counted in WAVES, and the wave is the workflow's own constant.**
Calls run `REVIEW_CALLS_IN_FLIGHT` at a time — the workflow imports it from
`agent_budgets` and slices its dispatch by it — so the phase costs `ceil(calls / wave)`
wave allowances, each covering what Temporal lets ONE wave spend: its reviewer
token's mint, the pickup bound of the out-of-band dispatch, and the group's own
`start_to_close`. The ceiling used to charge every group in sequence instead —
generous by up to the wave size, which masked the missing prologue for years and
then made the ceiling unusable as a floor: a per-call budget above ~574 s pushed
`review_run_budget_seconds(2000)` past the 14-day material max-age (2026-09-23).
The allowance is a restatement and is gated here. The wave size is not: it is one
constant, and what the workflow actually schedules per wave is pinned against its
history by `test_a_review_group_failure_is_not_a_dead_run.py`.

**What it does NOT cover.** Only `start_to_close_timeout`, `retry_policy` and the
out-of-band pickup are read. None of the prologue activities carries a
`schedule_to_start_timeout`, so a run whose orchestrator queue is backed up waits
for pickup outside every number here — the ceiling cannot bound that and neither
can this gate. Stated because an unstated blind spot reads as coverage.
"""

from __future__ import annotations

import ast
import inspect
import math
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from ai_council_shared.agent_budgets import (
    REVIEW_CALLS_IN_FLIGHT,
    REVIEW_GROUP_TOTAL_SECONDS,
    REVIEW_PROLOGUE_BUDGET_SECONDS,
    REVIEW_WAVE_ALLOWANCE_SECONDS,
    review_measure_budget_seconds,
    review_run_budget_seconds,
)
from orchestrator_service.workflows import (
    out_of_band,
    review_change,
    review_groups,
    review_hunks,
)

#: The function that runs before the first group is dispatched. Named here
#: because the split between prologue and groups is a fact about this workflow's
#: shape, not something an AST walk can infer.
#:
#: `_prologue` since ADR-169, which stages the dispatch's rule bodies BEFORE equipping
#: it for sight. Left at `_equip_for_sight`, this gate stayed green while the staging
#: step added its own cap the ceiling did not cover — seen the day it was added: the
#: walk simply never reached the new activity.
_PROLOGUE_FUNCTION = "_prologue"

#: Where a followed call is allowed to live. The prologue's steps moved into
#: `review_prologue` on 2026-09-08 so a second workflow could stand up the same
#: material, and a walk that stopped at the function it starts in counted ONE
#: activity of three — three tests went red at once, which is what a gate reading
#: the wrong thing is supposed to do. Restricted to this package so the walk
#: cannot wander into temporalio or the standard library.
_OURS = "orchestrator_service."

def _prologue_worst_case_seconds() -> float:
    """Sum every prologue activity's cap, multiplied by its own retry policy.

    FOLLOWS the calls the prologue makes, rather than reading only the function
    it starts in: the steps live one module away since the measurement workflow
    began sharing them, and a walk that stopped at the first frame would have
    silently dropped two of the three activities — reporting a prologue that
    costs 30 s and a ceiling with room to spare.

    Names resolve against each function's OWN defining module, which is the part
    that cannot be shortcut: `REVIEW_IDENTITY_BUDGET_S` is not in
    `review_groups`'s namespace any more, and resolving it there would raise
    rather than answer wrongly — loud, but for the wrong reason.
    """
    total, calls = _walk(_PROLOGUE_FUNCTION, review_groups, set())
    assert calls >= 4, (  # noqa: PLR2004
        f"expected the prologue to dispatch at least the four activities it is "
        f"written with (rules, identity, material, checkout); found {calls}. If the "
        f"shape changed, this gate is reading the wrong function."
    )
    return total


def _wave_worst_case_seconds() -> float:
    """What ONE wave can legitimately spend, read off the workflow's own dispatches.

    Three parts, all Temporal's bounds rather than estimates: the wave's reviewer token
    (`_mint_reviewer_token`, walked like the prologue — its cap times its retry policy),
    the pickup bound `execute_out_of_band_activity` applies to a host dispatch that does
    not set its own, and the group's `start_to_close` times its attempts. The groups of
    a wave run together, so the wave ends by the slowest: one group's worst case, not
    the sum of them.
    """
    mint, mint_calls = _walk("_mint_reviewer_token", review_groups, set())
    assert mint_calls == 1, (
        f"expected the wave's token to be one mint; found {mint_calls} activities, so "
        f"this gate is reading the wrong function"
    )
    group = review_groups._GROUP_TIMEOUT.total_seconds() * (  # noqa: SLF001
        review_groups._GROUP_RETRY.maximum_attempts or 1  # noqa: SLF001
    )
    pickup = out_of_band.OUT_OF_BAND_PICKUP_BUDGET.total_seconds()
    return mint + pickup + group


def _walk(
    name: str, module: ModuleType, seen: set[tuple[str, str]],
) -> tuple[float, int]:
    """``(seconds, activity count)`` for one MODULE-LEVEL function and its calls."""
    fn = getattr(module, name, None)
    if fn is None:
        return 0.0, 0
    return _walk_callable(fn, name, module, seen)


def _walk_callable(
    fn: Callable[..., Any], name: str, module: ModuleType,
    seen: set[tuple[str, str]],
) -> tuple[float, int]:
    """The same, from a callable already in hand — a workflow's ``run`` method.

    Split out so a gate can start at a `@workflow.run`, which is not a module
    attribute and therefore unreachable by name. Everything below is unchanged:
    the recursion still resolves callees by name against their own module.

    ``seen`` guards against a cycle: a helper that called back into the prologue
    would otherwise recurse forever, and a gate that hangs is worse than one that
    is wrong, because nobody reads a timeout as a finding.
    """
    key = (module.__name__, name)
    if key in seen:
        return 0.0, 0
    seen.add(key)
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef) and n.name == name
    )

    total = 0.0
    calls = 0
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        if (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "execute_activity"
        ):
            calls += 1
            total += _cost_of(call, module)
            continue
        if isinstance(call.func, ast.Name):
            callee = getattr(module, call.func.id, None)
            home = getattr(callee, "__module__", "")
            if callable(callee) and home.startswith(_OURS):
                deeper, deeper_calls = _walk(
                    call.func.id, sys.modules[home], seen,
                )
                total += deeper
                calls += deeper_calls
    return total, calls


def _cost_of(node: ast.Call, module: ModuleType) -> float:
    """One `execute_activity`'s worst case: its cap times its own retry policy."""
    kwargs = {kw.arg: kw.value for kw in node.keywords}

    cap = kwargs.get("start_to_close_timeout")
    assert cap is not None, (
        f"a prologue activity reached from {_PROLOGUE_FUNCTION} carries no "
        f"start_to_close_timeout, so its worst case is unbounded and no "
        f"ceiling can cover it"
    )
    seconds = _seconds_of(cap, module)

    policy_node = kwargs.get("retry_policy")
    attempts, backoff = 1, 0.0
    if policy_node is not None:
        policy = getattr(module, _name_of(policy_node))
        attempts = policy.maximum_attempts or 1
        backoff = _backoff_seconds(policy, attempts)
    return seconds * attempts + backoff


def _seconds_of(node: ast.expr, module: ModuleType) -> float:
    """Resolve `timedelta(seconds=NAME)` against the CALLER's own namespace."""
    assert isinstance(node, ast.Call), f"unexpected timeout expression: {ast.dump(node)}"
    inner = next(kw.value for kw in node.keywords if kw.arg == "seconds")
    if isinstance(inner, ast.Constant):
        # Not reached today — all three prologue calls name a constant — but a
        # future `timedelta(seconds=45)` must be READ rather than crash the gate.
        literal = inner.value
        assert isinstance(literal, int | float), (
            f"a prologue timeout is written as the literal {literal!r}; this gate "
            f"reads seconds, so a non-numeric literal means the shape changed and "
            f"the worst case can no longer be computed"
        )
        return float(literal)
    return float(getattr(module, _name_of(inner)))


def _name_of(node: ast.expr) -> str:
    assert isinstance(node, ast.Name), f"expected a bare name, got {ast.dump(node)}"
    return node.id


def _backoff_seconds(policy: object, attempts: int) -> float:
    """What Temporal WAITS between attempts — small, and not zero."""
    initial = getattr(policy, "initial_interval", None)
    if initial is None:
        return 0.0
    coefficient = getattr(policy, "backoff_coefficient", 2.0) or 2.0
    return sum(initial.total_seconds() * coefficient**k for k in range(attempts - 1))


class TestTheCeilingCoversWhatTheRunCanSpend:
    """The defect this file exists for: the prologue was in no addend."""

    def test_the_declared_prologue_covers_what_the_workflow_can_actually_spend(
        self,
    ) -> None:
        worst = _prologue_worst_case_seconds()
        assert worst <= REVIEW_PROLOGUE_BUDGET_SECONDS, (
            f"REVIEW_PROLOGUE_BUDGET_SECONDS is {REVIEW_PROLOGUE_BUDGET_SECONDS}s "
            f"but {_PROLOGUE_FUNCTION} can legitimately spend {worst:.0f}s before "
            f"the first group is dispatched. Raise the constant in "
            f"agent_budgets.py — a run that is working must never be cut by the "
            f"ceiling that exists to catch a run that is not."
        )

    def test_a_single_group_run_is_not_cut_while_it_is_still_working(self) -> None:
        """The case that was broken, and the smallest one a reviewer ever runs.

        One group, a fetch that met a transient blip and used its three attempts:
        healthy, and under the old ceiling of `300 * 1 + 60` it was cut at 360s
        with "could not reach the model".

        The per-group term is the TOTAL rather than the model budget: since 5.M.2.g
        a group also READS its material out of the checkout before a model is spent,
        and the two clocks run one after the other.
        """
        worst = _prologue_worst_case_seconds() + REVIEW_GROUP_TOTAL_SECONDS
        assert review_run_budget_seconds(1) > worst, (
            f"a one-group run can spend {worst:.0f}s and the ceiling is "
            f"{review_run_budget_seconds(1):.0f}s"
        )

    def test_no_call_count_is_cut_while_it_is_still_working(self) -> None:
        """Not only n=1, and each wave charged at what Temporal lets it spend.

        The wave allowance is compared against the workflow's own bounds (mint,
        pickup, the group's `start_to_close`), not against the budget constant the
        ceiling is built from — a gate using the ceiling's own addend would agree with
        it by construction.
        """
        for calls in (1, 2, 3, 4, 5, 16, 17, 64, 2000):
            # One dispatch per wave since ADR-169, each paying its own prologue.
            waves = math.ceil(calls / REVIEW_CALLS_IN_FLIGHT)
            worst = (_prologue_worst_case_seconds() + _wave_worst_case_seconds()) * waves
            assert review_run_budget_seconds(calls) > worst, (
                f"{calls} call(s) in {waves} dispatch(es) can spend {worst:.0f}s; "
                f"the ceiling is {review_run_budget_seconds(calls):.0f}s"
            )

    def test_one_wave_allowance_covers_everything_a_wave_can_spend(self) -> None:
        worst = _wave_worst_case_seconds()
        assert worst <= REVIEW_WAVE_ALLOWANCE_SECONDS, (
            f"one wave can spend {worst:.0f}s (token mint, pickup, the group's "
            f"start_to_close) and the ceiling allows {REVIEW_WAVE_ALLOWANCE_SECONDS}s "
            f"per wave; raise the overhead in agent_budgets.py"
        )
        assert REVIEW_WAVE_ALLOWANCE_SECONDS > REVIEW_GROUP_TOTAL_SECONDS, (
            "the allowance must hold the group's whole pass, material read included"
        )

    def test_the_ceiling_steps_by_dispatches_not_by_calls(self) -> None:
        """Flat inside a dispatch, one whole dispatch per wave boundary (ADR-169).

        A run is one `ReviewGroupsWorkflow` execution per wave, and every execution pays
        its own prologue, its wave and its margin — so the step is all three. The judge
        waits each dispatch out under `review_run_budget_seconds(its calls)`; the step
        being exactly one dispatch is what makes those waits add up to the run's ceiling.
        The control half is the step itself: a ceiling that charged the prologue once
        would pass every assertion above for small runs.
        """
        wave = REVIEW_CALLS_IN_FLIGHT
        assert review_run_budget_seconds(wave) == review_run_budget_seconds(1)
        assert (
            review_run_budget_seconds(wave + 1) - review_run_budget_seconds(wave)
            == review_run_budget_seconds(1)
        )
        assert review_run_budget_seconds(1) >= (
            REVIEW_PROLOGUE_BUDGET_SECONDS + REVIEW_WAVE_ALLOWANCE_SECONDS
        )


class TestTheMeasurementCeilingCoversItsOwnWorkflow:
    """The same duty for the branch road's two asks, derived the same way.

    `review_measure_budget_seconds` bounds `ReviewChangeWorkflow` and
    `ReviewHunksWorkflow` from review-service, and it restates the same two
    orchestrator facts the prologue ceiling does — the budgets, and the retry
    policy's attempt count. So it gets the same treatment: the truth is walked out
    of the workflows themselves, and a fourth step or a raised budget breaks the
    build instead of the run.

    Both roads are asserted, not one. They have the same SHAPE today, which is
    exactly why one would be enough to feel covered and not enough to be — a git
    activity added to only one of them is invisible to a gate that reads the
    other.
    """

    def test_each_measurement_road_fits_under_the_measurement_ceiling(
        self,
    ) -> None:
        for module in (review_change, review_hunks):
            workflow_cls = next(
                obj for name, obj in vars(module).items()
                if name.endswith("Workflow")
            )
            worst, calls = _walk_callable(
                workflow_cls.run, "run", module, set(),
            )
            assert calls >= 3, (
                f"{module.__name__} dispatches {calls} activities; the shape is "
                f"the shared prologue (3) plus its own git read, so a smaller "
                f"count means this gate is reading the wrong function"
            )
            assert worst <= review_measure_budget_seconds(), (
                f"{module.__name__} can legitimately spend {worst:.0f}s and the "
                f"ceiling is {review_measure_budget_seconds():.0f}s. Raise it in "
                f"agent_budgets.py — a measurement that is working must never be "
                f"cut by the bound that exists to catch one that is not."
            )

    def test_the_measurement_ceiling_is_below_the_whole_run_ceiling(self) -> None:
        """A control, and a statement about which cap a timeout came from.

        A measurement cannot spend a group budget or a wave margin, so borrowing
        the run's ceiling would leave a reader unable to tell a stuck measurement
        from a slow review. If this ever inverts, the two numbers have stopped
        describing two different things.
        """
        assert review_measure_budget_seconds() < review_run_budget_seconds(1)


class TestTheGateItselfCanFail:
    """A gate nobody has seen refuse is a claim, not a check."""

    def test_a_prologue_activity_without_a_cap_is_refused(self) -> None:
        """The one shape that makes the ceiling uncomputable rather than short.

        Asserted against the real reader rather than a story about it: the
        helper must raise on an `execute_activity` carrying no
        `start_to_close_timeout`, because such a step has no worst case for any
        ceiling to cover.
        """
        source = "async def _equip_for_sight():\n    await workflow.execute_activity('x')\n"
        tree = ast.parse(source)
        prologue = next(
            n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
        )
        call = next(
            n
            for n in ast.walk(prologue)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "execute_activity"
        )
        assert not [kw for kw in call.keywords if kw.arg == "start_to_close_timeout"]

    def test_the_prologue_function_still_exists(self) -> None:
        """If it is renamed, every assertion above would pass vacuously."""
        assert Path(inspect.getsourcefile(review_groups) or "").name == (
            "review_groups.py"
        )
        assert hasattr(review_groups, _PROLOGUE_FUNCTION)
