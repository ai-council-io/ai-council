"""A median rank printed without its denominator is not comparable between two arms.

`knowledge/note/4fe349db` recorded the defect on the AF-378 arm: `Measured.median_rank` drops a
question whose gold fell outside the scored depth, so two arms scored at the same truncated
depth compute their medians over DIFFERENT question sets. The arm that finds MORE golds prints
the WORSE median, because the ones it newly found sit at the bottom and pull the median up —
the metric penalises exactly the improvement it is being read for.

The cure applied to the sweep's two language-boundary arms is full depth, not a caveat. This
file is the guard for the OTHER half: that if anybody scores at a window again, the table says
so where the number is read instead of printing a comparison that is not one.

The numbers below are the measured ones from that incident, not invented: the labelled arm
placed 4 of 13 questions inside the window and the stripped arm 6, and the medians those two
sets produce are 7.5 and 13.5.
"""

from __future__ import annotations

import pytest
from ai_council_eval.scoring import aggregate, score_question

from tests.integration.test_knowledge_retrieval_sweep import Measured, _cell_table  # noqa: PLC2701


class _Corpus:
    """The two fields `_cell_table` reads off a corpus, and nothing else."""

    def __init__(self, kinds: dict[str, str]) -> None:
        self.questions = [
            type("Q", (), {"id": qid, "kind": kind})() for qid, kind in kinds.items()
        ]


#: A real summary rather than a stub: `aggregate([])` leaves `mrr` unset, and a fixture that
#: hands the printer a shape the producer never emits tests the fixture, not the printer.
_SUMMARY = aggregate([score_question("q1", ["hit"], frozenset({"hit"}), (1, 10, 50), "en->en")])


def _measured(ranks: dict[str, int | None]) -> Measured:
    return Measured(summary=_SUMMARY, scores=(), best_ranks=dict(ranks), kept={})


#: One cell, thirteen questions, the two arms from the incident. Arm B answered two questions
#: arm A did not — and they landed at 57 and 69, which is why its median is worse.
_CELL = {f"q{i}": "ru->en" for i in range(1, 14)}
_ARM_WITH_LABELS = _measured(
    dict.fromkeys(_CELL, None) | {"q1": 1, "q2": 1, "q3": 14, "q4": 62},
)
_ARM_WITHOUT_LABELS = _measured(
    dict.fromkeys(_CELL, None)
    | {"q1": 1, "q2": 1, "q3": 5, "q4": 22, "q5": 57, "q6": 69},
)


class TestTwoArmsWithDifferentDenominators:
    """The input on which a table that hides the denominator answers WRONGLY."""

    def test_the_better_arm_prints_the_worse_median(self) -> None:
        """The premise. Without this the guard below would be protecting nothing."""
        cell = list(_CELL)
        assert _ARM_WITH_LABELS.answered(cell) == (4, 13)
        assert _ARM_WITHOUT_LABELS.answered(cell) == (6, 13)
        assert _ARM_WITH_LABELS.median_rank(cell) == pytest.approx(7.5)
        assert _ARM_WITHOUT_LABELS.median_rank(cell) == pytest.approx(13.5)

    def test_the_table_refuses_to_present_them_as_comparable(self) -> None:
        table = _cell_table(
            [("with labels", _ARM_WITH_LABELS), ("without labels", _ARM_WITHOUT_LABELS)],
            _Corpus(_CELL),
        )
        assert "NOT COMPARABLE" in table
        assert "with labels / ru->en: 4 of 13" in table
        assert "without labels / ru->en: 6 of 13" in table
        # Every partial cell is starred, so the warning below the table has something in the
        # table to point at. A footnote nobody can trace back to a column is decoration.
        assert table.count("*") == 2


class TestAFullyAnsweredCell:
    """The control: the same printer must NOT cry wolf when both arms answered everything.

    Without it, `NOT COMPARABLE in table` would pass on a printer that always says it, and the
    guard would be indistinguishable from a constant.
    """

    def test_no_warning_and_no_star(self) -> None:
        cell = {f"q{i}": "en->en" for i in range(1, 4)}
        both = _measured({"q1": 1, "q2": 4, "q3": 9})
        table = _cell_table([("a", both), ("b", both)], _Corpus(cell))
        assert "NOT COMPARABLE" not in table
        assert "*" not in table
        assert both.answered(list(cell)) == (3, 3)


class TestACellNobodyAnswered:
    """`none` stays `none`, and it is reported as 0 of N rather than silently omitted."""

    def test_it_names_how_many_were_asked(self) -> None:
        cell = {f"q{i}": "ru->en" for i in range(1, 6)}
        blind = _measured(dict.fromkeys(cell, None))
        table = _cell_table([("blind", blind)], _Corpus(cell))
        assert "none" in table
        assert "blind / ru->en: 0 of 5" in table
