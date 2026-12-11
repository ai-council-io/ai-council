"""A project's daily budget for agent work starts each UTC day and is never zero (KC-2.18, R-KR-53)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from ai_council_shared.work_budget import (
    BUDGET_SOURCE_CHOSEN,
    BUDGET_SOURCE_DEFAULT,
    BUDGET_SOURCE_UNLIMITED,
    KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
    budget_in_force,
    budget_left,
    checked_budget,
    day_start,
)

pytestmark = pytest.mark.requirement("R-KR-53")


class TestADayStartsAtUtcMidnight:
    def test_a_moment_falls_in_its_utc_day(self) -> None:
        assert day_start(datetime(2026, 10, 7, 23, 59, 59, tzinfo=UTC)) == datetime(2026, 10, 7, tzinfo=UTC)

    def test_a_moment_in_another_zone_is_read_in_utc(self) -> None:
        """01:30 in Moscow is 22:30 UTC of the day before — the budget's day is UTC's."""
        moscow = timezone(timedelta(hours=3))
        assert day_start(datetime(2026, 10, 8, 1, 30, tzinfo=moscow)) == datetime(2026, 10, 7, tzinfo=UTC)

    def test_a_naive_moment_is_utc(self) -> None:
        assert day_start(datetime(2026, 10, 7, 12, 0)) == datetime(2026, 10, 7, tzinfo=UTC)


class TestABudgetIsAPositiveNumberOrNone:
    @pytest.mark.parametrize("value", [1, 50, 10_000])
    def test_a_positive_whole_number_is_a_budget(self, value: int) -> None:
        assert checked_budget(value) == value

    def test_none_is_no_limit(self) -> None:
        assert checked_budget(None) is None

    @pytest.mark.parametrize("value", [0, -3, 2.5, "10", True])
    def test_anything_else_is_refused_and_says_how_to_stop(self, value: object) -> None:
        with pytest.raises(ValueError, match="switch it off"):
            checked_budget(value)


class TestWhatIsLeft:
    def test_no_limit_has_nothing_to_count_down(self) -> None:
        assert budget_left(None, 500) is None

    def test_what_is_spent_comes_off_and_never_below_zero(self) -> None:
        assert (budget_left(10, 3), budget_left(10, 10), budget_left(10, 14)) == (7, 0, 0)


class TestABudgetInForce:
    """What a stored section means (KR-6): an absent key is the installation's default, and "no
    limit" is a value a person chose — the two were one and the same until KR-6."""

    def test_an_absent_key_is_the_installations_default(self) -> None:
        in_force = budget_in_force({}, "daily_budget", KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT)
        assert (in_force.budget, in_force.source) == (
            KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT, BUDGET_SOURCE_DEFAULT,
        )

    def test_the_knowledge_reviews_default_is_finite(self) -> None:
        """The whole point of KR-6's safety catch: nothing is unlimited unless somebody said so."""
        assert KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT == 150

    def test_a_stored_none_is_no_limit_and_says_a_person_chose_it(self) -> None:
        in_force = budget_in_force(
            {"daily_budget": None}, "daily_budget", KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
        )
        assert (in_force.budget, in_force.source) == (None, BUDGET_SOURCE_UNLIMITED)

    def test_a_stored_number_is_the_chosen_budget(self) -> None:
        in_force = budget_in_force(
            {"daily_budget": 40}, "daily_budget", KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
        )
        assert (in_force.budget, in_force.source) == (40, BUDGET_SOURCE_CHOSEN)

    @pytest.mark.parametrize("value", [0, -3, 2.5, "10", True])
    def test_a_stored_value_that_is_no_budget_is_refused(self, value: object) -> None:
        with pytest.raises(ValueError, match="switch it off"):
            budget_in_force({"daily_budget": value}, "daily_budget", 150)

    def test_a_caller_whose_default_is_no_limit_keeps_it(self) -> None:
        """Ticket distillation's default is unchanged by KR-6, and one reader serves both."""
        in_force = budget_in_force({}, "daily_budget", None)
        assert (in_force.budget, in_force.source) == (None, BUDGET_SOURCE_DEFAULT)
