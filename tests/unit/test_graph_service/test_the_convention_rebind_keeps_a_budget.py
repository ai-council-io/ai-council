"""The convention rebind returns under its own budget, says its coverage, and advances a frontier.

## What production showed (2026-09-20 … 22, Prometheus ``activity_timeout``, read-only)

``rebind_conventions`` hit its two-minute ``start_to_close`` on big-crm in every analysis
since 2026-09-20. The orchestrator swallows that as "(non-critical)", so nothing said how many of
the project's 118 entity-scoped conventions had been re-bound — and, the pass being unordered, the
same prefix was re-bound every time while the rest kept bindings from whenever they last fit.

That is the defect the KNOWLEDGE rebind was fixed for on 2026-08-23
(``test_rebind_advances_a_frontier.py``): a budget below the caller's, a coverage figure, and
least-recently-bound first. The convention rebind had none of the three. These tests hold the same
three properties for it.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from graph_service.domain import conventions as conv

_CONDITIONS = json.dumps(
    {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "Anchor"}]},
)


class _Repo:
    """Answers the listing and the condition reads; every binding costs simulated time."""

    def __init__(self, fqns: list[str], *, seconds_per_bind: float = 0.0) -> None:
        self._fqns = fqns
        self._seconds = seconds_per_bind
        self.clock = 0.0
        self.listing_cypher = ""
        self.bound: list[str] = []
        self.stamped: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "RETURN c.fqn AS fqn" in cypher and "binding_conditions" not in cypher:
            self.listing_cypher = cypher
            return [{"fqn": fqn} for fqn in self._fqns]
        if "c.binding_conditions AS bc" in cypher:
            return [{"bc": _CONDITIONS, "scope": "entity", "enabled": "true"}]
        if "CREATE (c)-[:APPLIES_TO" in cypher:
            self.bound.append(str(params["conv_fqn"]))
            self.clock += self._seconds
            return [{"bound": 1}]
        if "SET c.bound_at" in cypher:
            self.stamped.append(str(params["fqn"]))
        return []


async def test_a_pass_that_runs_out_of_budget_returns_its_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The caller must get an answer, not a corpse: a killed activity says nothing at all."""
    repo = _Repo([f"c{i}" for i in range(20)], seconds_per_bind=10.0)
    monkeypatch.setattr(conv, "REBIND_BUDGET_S", 50.0)
    monkeypatch.setattr(conv.time, "monotonic", lambda: repo.clock)

    result = await conv.rebind_all_conventions(repo, "proj")  # type: ignore[arg-type]

    assert result["conventions_available"] == 20
    assert 0 < result["conventions_processed"] < 20, "must stop early, and must have done work"
    assert repo.clock <= 50.0 + 10.0, "overshoot is bounded by one convention's binding"


async def test_a_pass_within_budget_covers_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the bound must not become a cap on a project that fits."""
    repo = _Repo([f"c{i}" for i in range(5)], seconds_per_bind=1.0)
    monkeypatch.setattr(conv, "REBIND_BUDGET_S", 100.0)
    monkeypatch.setattr(conv.time, "monotonic", lambda: repo.clock)

    result = await conv.rebind_all_conventions(repo, "proj")  # type: ignore[arg-type]

    assert result["conventions_processed"] == result["conventions_available"] == 5


async def test_the_listing_is_ordered_least_recently_bound_first() -> None:
    """Asserted on what the STORE is asked for: a fake returns whatever order it was given, so it
    cannot tell an ordered pass from an unordered one. Unordered, a pass that never finishes
    re-binds the same prefix forever."""
    repo = _Repo(["a", "b"])

    await conv.rebind_all_conventions(repo, "proj")  # type: ignore[arg-type]

    tail = repo.listing_cypher.split("ORDER BY", 1)
    assert len(tail) == 2, "an unordered pass repeats itself forever"
    assert "bound_at" in tail[1]


async def test_every_convention_the_pass_reaches_is_stamped() -> None:
    """An ordering keyed on a stamp nobody writes is an ordering by nothing."""
    repo = _Repo(["a", "b", "c"])

    await conv.rebind_all_conventions(repo, "proj")  # type: ignore[arg-type]

    assert repo.stamped == ["a", "b", "c"]


def test_the_budget_stays_under_the_activity_budget() -> None:
    """The relationship, not either number: the function returns FIRST, or its caller kills it
    and the coverage line disappears again."""
    from orchestrator_service.workflows.analyze_project import REBIND_ACTIVITY_BUDGET

    assert REBIND_ACTIVITY_BUDGET.total_seconds() > conv.REBIND_BUDGET_S
