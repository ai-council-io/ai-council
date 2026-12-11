"""The completion checkpoint within an agent's channel at the end of a turn.

A hook whose agent cuts a held turn's reason past a size names that size (`budget_chars`); Codex
0.169.0 cuts past 10 000 bytes (`knowledge/note/25772a560c844e75988872e0fd76bf60`). The checkpoint
is then rendered so that it fits:

1. whole, when it already does;
2. otherwise the rules the template shows, one at a time — those bound to the changed files before
   the project-wide ones — each WHOLE, while the render still fits; the rest counted on one line
   that names none of them (`rules_not_shown`);
3. when even no rule leaves room, the problem rows counted the same way (`problems_not_shown`).

What it does not do: shorten any text, or promise to fit. The parts it never drops — the items, the
uncommitted files, the closing steps — can by themselves exceed a tiny budget; the hook measures
what it got in its agent's own unit and says so rather than print it.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

Render = Callable[[dict[str, Any]], str]


def _shown(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules the template prints: with the window's record, those the window does not hold;
    with only word that a rulebook went out, those not of project scope; otherwise all of them."""
    rules = list(ctx.get("must_conventions") or [])
    if ctx.get("window_record"):
        return [r for r in rules if not r.get("in_window")]
    if ctx.get("rules_already_delivered"):
        return [r for r in rules if r.get("scope") != "project"]
    return rules


def _bound_first(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rules, key=lambda r: r.get("scope") == "project")


def _with_rules(ctx: dict[str, Any], kept: list[dict[str, Any]], dropped: int) -> dict[str, Any]:
    shown_ids = {id(r) for r in _shown(ctx)}
    keep_ids = {id(r) for r in kept}
    rules = [r for r in ctx.get("must_conventions") or [] if id(r) not in shown_ids or id(r) in keep_ids]
    return {**ctx, "must_conventions": rules, "rules_not_shown": dropped}


def _without_problems(ctx: dict[str, Any]) -> dict[str, Any]:
    rows = ctx.get("smells_in_area") or []
    if not rows:
        return ctx
    return {**ctx, "smells_in_area": [], "problems_not_shown": len(rows)}


def fit(ctx: dict[str, Any], render: Render, budget: int | None) -> str:
    """The checkpoint rendered from `ctx`, within `budget` characters where one is named."""
    whole = render(ctx)
    if budget is None or len(whole) <= budget:
        return whole
    candidates = _bound_first(_shown(ctx))
    base = ctx
    if len(render(_with_rules(base, [], len(candidates)))) > budget:
        base = _without_problems(ctx)
    kept: list[dict[str, Any]] = []
    for rule in candidates:
        trial = _with_rules(base, [*kept, rule], len(candidates) - len(kept) - 1)
        if len(render(trial)) <= budget:
            kept.append(rule)
    return render(_with_rules(base, kept, len(candidates) - len(kept)))
