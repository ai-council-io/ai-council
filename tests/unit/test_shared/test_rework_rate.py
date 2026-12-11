"""An unmeasurable rework rate must not be reported as the healthiest value.

The defect (AF-374): both producers ended `... if total else 0.0`, so a session whose
edited-file list was empty scored a perfect 0.0 — indistinguishable from a session that
edited twenty files and had none of them come back.
"""
from __future__ import annotations

import pytest
from ai_council_shared.rework import is_measurable, rework_rate


class TestAnEmptyDenominatorIsNotAZeroRate:
    def test_no_edited_files_gives_none(self) -> None:
        assert rework_rate(0, 0) is None, (
            "a session with no edited files was measured over nothing; 0.0 would report "
            "the best possible outcome for the sessions least is known about"
        )

    def test_none_is_not_falsy_zero(self) -> None:
        """The control that keeps the distinction usable downstream.

        `0.0` and `None` are both falsy, so a reader written as `if rate:` treats them
        alike. Anything acting on the difference must compare against None explicitly, and
        this test states that the two values are genuinely different objects.
        """
        assert rework_rate(0, 0) is not rework_rate(0, 4)
        assert rework_rate(0, 4) == 0.0

    def test_a_real_zero_survives(self) -> None:
        """The other half: 'measured, nothing came back' must still be reportable."""
        assert rework_rate(0, 7) == 0.0


class TestTheRateItself:
    @pytest.mark.parametrize(
        ("touched", "total", "expected"),
        [(1, 4, 0.25), (4, 4, 1.0), (3, 6, 0.5)],
    )
    def test_share_of_files_touched_again(
        self, touched: int, total: int, expected: float,
    ) -> None:
        assert rework_rate(touched, total) == expected


class TestARowWhoseDenominatorWasNeverRecorded:
    """The state the 238 pre-existing outcome rows are in, and it is not zero.

    They were written by a converter that stamped the proto3 default 0.0 for a rate nothing
    had measured. Their denominator is NULL and stays NULL — backfilling one would assert a
    count nobody took — so a reader must be able to ask about that state directly.
    """

    def test_a_missing_denominator_is_not_measurable(self) -> None:
        assert is_measurable(None) is False

    def test_it_is_answered_the_same_way_as_an_empty_one(self) -> None:
        """Both mean "no rate here", and a surface renders both as an em dash."""
        assert is_measurable(None) == is_measurable(0)

    def test_a_recorded_denominator_still_measures(self) -> None:
        """The control: admitting None must not make the predicate answer False always."""
        assert is_measurable(1) is True


class TestOnePredicateForBothSides:
    """A reader holding only the stored denominator asks the same question as the producer.

    If these two ever disagree, a row stored as unmeasurable would be rendered as a rate, or
    the reverse — the failure that follows from one idea having two implementations.
    """

    @pytest.mark.parametrize("total", [0, 1, 2, 50])
    def test_the_predicate_agrees_with_the_computation(self, total: int) -> None:
        assert is_measurable(total) is (rework_rate(0, total) is not None)
