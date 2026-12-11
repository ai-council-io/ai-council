"""A run reports what it had RULES to judge against, in three buckets.

Coverage answers how much of the change was looked at. It does not answer what it
was looked at FOR, and the two come apart completely: ``RuleSet.rules == ()`` is a
legitimate answer ("no rule binds to this path"), it resolves into a perfectly
good fingerprint, and the unit is then stored as reviewed. So a run over an EMPTY
rulebook produces coverage byte-identical to a run that checked everything and
found nothing — the strongest claim this service makes, over a search that could
not have found anything.

Measured on the live install 2026-09-02, whole deployment::

    MATCH (c:Convention) WHERE c.deleted_at IS NULL AND c.enabled = 'true'
    RETURN coalesce(c.audience,'<unset>'), count(*)
    -> authoring 435 · review audience ABSENT ENTIRELY

Every review run today is a run against zero rules, so this is the ordinary case
and not an edge.

## Why THREE buckets, and why this file exists

Two would fold a fault into a configuration. ``without_rules`` is the project not
having written review rules; ``unknown`` is the rule set failing to read, or a
path with no entry at all. Reported as one number, "0 of 10 had rules" means
either — and the two have opposite fixes: write some rules, or find out why the
read failed.

The distinction was measured to be UNPROTECTED before this file: folding
``unknown`` into ``without_rules`` in `run_review` left all 388 review-service
tests green. That is a survived mutation, and it is what this file kills.
"""
from __future__ import annotations

import pytest
from review_service.domain.reconcile import RuleReach
from review_service.domain.unit_identity import DiffFile
from review_service.rules_reader import RuleSet

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _hunk,
    _Judge,
    _rules,
    _run,
)


def _silent() -> _Judge:
    """A judge that answers every group with no findings.

    `_Judge()` with no script already answers every anchor with an empty findings
    list, which is what this file needs: the reach is decided BEFORE any model is
    asked, so what the model says is irrelevant — but it must ANSWER, or the units
    fail and the buckets under test stop being the thing that varies.
    """
    return _Judge()


async def _reach(rules: dict[str, RuleSet], *paths: str) -> tuple[RuleReach | None, int]:
    """The reach a run reports over ``paths``, and the selection it covered."""
    report = await _run(
        files=[DiffFile(operation="modified", path=p) for p in paths],
        hunks=[_hunk(p) for p in paths],
        rules=rules,
        judge=_silent(),
    )
    return report.coverage.rule_reach, report.coverage.selected


@pytest.mark.asyncio
async def test_every_ruled_unit_is_counted_as_ruled() -> None:
    """The control. Without it every assertion below passes on a zeroed reach."""
    reach, selected = await _reach(_rules("a.py", "b.py"), "a.py", "b.py")

    assert reach == RuleReach(with_rules=2, without_rules=0, unknown=0), reach
    assert selected == 2


@pytest.mark.asyncio
async def test_an_empty_rule_set_is_without_rules_and_never_unknown() -> None:
    """`rules=()` is an ordinary answer: nobody wrote a rule for this path."""
    rules = {p: RuleSet(path=p, rules=()) for p in ("a.py", "b.py")}

    reach, _ = await _reach(rules, "a.py", "b.py")

    assert reach == RuleReach(with_rules=0, without_rules=2, unknown=0), reach


@pytest.mark.asyncio
async def test_an_unreadable_rule_set_is_unknown_and_never_without_rules() -> None:
    """The discriminating input, and the one that was missing.

    A set that could not be read is a FAULT. Counted as `without_rules` it would
    report "the project has written no review rules" about a graph read that
    failed — sending whoever reads it to write rules that may already exist,
    while the actual failure goes unmentioned.

    This is the assertion that kills the survived mutation named in the docstring:
    `unknown += 1` -> `without_rules += 1` leaves every other test green.
    """
    rules = {
        p: RuleSet(path=p, rules=None, reason="graph-service refused")
        for p in ("a.py", "b.py")
    }

    reach, _ = await _reach(rules, "a.py", "b.py")

    assert reach == RuleReach(with_rules=0, without_rules=0, unknown=2), reach


@pytest.mark.asyncio
async def test_a_path_the_rulebook_never_mentions_is_unknown_too() -> None:
    """Absent from the mapping is not the same as present-and-empty.

    A path with no entry means nobody answered for it — the same fault as an
    unreadable set, arriving by a different road. Reading it as "no rules bind
    here" would invent an answer the rulebook never gave.
    """
    reach, selected = await _reach(_rules("a.py"), "a.py", "b.py")

    assert reach == RuleReach(with_rules=1, without_rules=0, unknown=1), reach
    assert selected == 2


@pytest.mark.asyncio
async def test_the_three_buckets_account_for_every_selected_unit() -> None:
    """`reach.total == coverage.selected`, over a MIXED run.

    Asserted here rather than with a runtime assert in `run_review`: an assert is
    stripped under -O, and the property belongs where a reader can watch it fail.
    A uniform run would satisfy this by accident, so all three buckets are
    non-zero.
    """
    rules = {
        "ruled.py": _rules("ruled.py")["ruled.py"],
        "bare.py": RuleSet(path="bare.py", rules=()),
        "broken.py": RuleSet(path="broken.py", rules=None, reason="refused"),
    }

    reach, selected = await _reach(rules, "ruled.py", "bare.py", "broken.py", "absent.py")

    assert reach is not None
    assert (reach.with_rules, reach.without_rules, reach.unknown) == (1, 1, 2), reach
    assert reach.total == selected == 4
