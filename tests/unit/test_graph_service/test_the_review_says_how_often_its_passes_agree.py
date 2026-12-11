"""The panel says how often a second opinion agrees with the first (ADR-195, KC-2.6, R-KR-19).

The share is shown by its one-sided 95 % lower bound (Clopper–Pearson), as the reviewer's precision
is (R-KR-20): ten agreements out of ten prove a share of at least 0.74, not 1. Pinned here as pure
rules: the bound and the counts a project's health carries. The read off the graph is held
against Neo4j in `tests/integration/test_a_review_run_takes_its_requests_once_neo4j.py`.

What it no longer pins: a floor the share is judged against. Marks apply on their own since
KC-2.19 — a verdict waits only when its own second opinion did not confirm it — so no share gates
anything, and none is sent as one.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest
from graph_service.domain import claim_review_queue
from graph_service.domain.claim_review_queue import lower_bound, review_health

pytestmark = pytest.mark.requirement("R-KR-19")

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


def _tail_at_least(successes: int, trials: int, p: float) -> float:
    """P(X >= successes) for X ~ Binomial(trials, p) — summed plainly, the test's own oracle."""
    return sum(
        math.comb(trials, i) * p**i * (1 - p) ** (trials - i) for i in range(successes, trials + 1)
    )


# --- the bound ------------------------------------------------------------------------------------


def test_nothing_compared_has_no_bound() -> None:
    assert lower_bound(0, 0) is None


def test_no_agreement_bounds_the_share_at_zero() -> None:
    assert lower_bound(0, 12) == 0.0


def test_all_agreeing_has_the_closed_form() -> None:
    # Ten of ten: the share is at least 0.05 ** (1 / 10) at 95 % — 0.741, not 1.
    assert lower_bound(10, 10) == pytest.approx(0.05 ** (1 / 10), abs=1e-9)
    assert lower_bound(10, 10) < 0.8 < lower_bound(14, 14)  # type: ignore[operator]


def test_no_share_is_a_floor_since_marks_apply_on_their_own() -> None:
    """KC-2.19: nothing reads a floor, so the module declares none a panel could show as a rule."""
    assert not [name for name in vars(claim_review_queue) if name.endswith("_FLOOR")]


@pytest.mark.parametrize(("successes", "trials"), [(9, 10), (17, 20), (45, 50), (190, 200), (3, 7)])
def test_the_bound_is_where_seeing_that_many_becomes_rarer_than_five_in_a_hundred(
    successes: int, trials: int,
) -> None:
    bound = lower_bound(successes, trials)

    assert bound is not None
    assert _tail_at_least(successes, trials, bound) == pytest.approx(0.05, abs=1e-6)
    assert bound < successes / trials


def test_more_agreement_never_lowers_the_bound() -> None:
    bounds = [lower_bound(k, 30) for k in range(31)]

    assert bounds == sorted(bounds)  # type: ignore[type-var]


# --- what a project's health carries ------------------------------------------------------------


def test_a_project_s_health_carries_its_comparisons_and_their_share() -> None:
    rows = [{"project_id": "p", "status": "answered", "event_at": "2026-10-01T11:00:00+00:00",
             "ended_at": "2026-10-01T11:30:00+00:00"}]

    [health] = review_health(rows, NOW, comparisons={"p": (8, 6)})

    assert (health.compared, health.agreed, health.agreement) == (8, 6, 0.75)
    assert health.agreement_lower_bound == lower_bound(6, 8)
    assert not hasattr(health, "application_held_because"), "marks apply on their own (KC-2.19)"


def test_a_project_without_comparisons_says_its_agreement_is_not_known() -> None:
    rows = [{"project_id": "p", "status": "pending", "event_at": "2026-10-01T11:00:00+00:00"}]

    [health] = review_health(rows, NOW)

    assert (health.compared, health.agreement, health.agreement_lower_bound) == (0, None, None)


def test_a_project_with_comparisons_and_no_request_in_the_window_still_shows() -> None:
    [health] = review_health([], NOW, comparisons={"p": (3, 3)})

    assert (health.project_id, health.state, health.compared) == ("p", "idle", 3)
