"""An impediment report whose fields carry the markup of the call that wrote it is repaired (ADR-144).

Production held 14 reports on 2026-09-23 (read-only SQL); 6 were glued, in these shapes (values
replaced, markup and order verbatim):

    could_not      …</could_not>\\n<parameter name="worked_around">…                      3 rows
    could_not      …</could_not>\\n<parameter name="worked_around">…</worked_around>\\n
                   <parameter name="would_unblock">…</would_unblock>\\n<parameter name="reported_by">…
    worked_around  …</worked_around>\\n<parameter name="would_unblock">…</parameter>\\n
                   <parameter name="reported_by">…
    could_not      …</could_not>\\n<parameter name="worked_around">…</worked_around>\\n
                   <parameter name="would_unblock">…</would_unblock>\\n<parameter name="subject">…

Every glued parameter landed on an EMPTY column — except `reported_by`, which the gateway had
already filled with the authenticated principal because the call's own `reported_by` was inside
another field. Both rows carrying a glued `reported_by` held an email there (hashes compared, no
values read). The controls are production's: a report quoting `<knowledge …>…</knowledge>` in its
own words, and one naming placeholders `<session-dir>/<project>`.
"""
from __future__ import annotations

import pytest
from sqlalchemy import String
from state_service.impediment_markup_repair import (
    REPAIRABLE_FIELDS,
    ReportRepair,
    plan_report_repair,
)
from state_service.models import AgentImpedimentReport

PRINCIPAL = "someone@example.test"


def _report(**fields: str) -> dict[str, str]:
    row = {"id": "r-1", "subject": "", "could_not": "", "worked_around": "", "would_unblock": "",
           "reported_by": PRINCIPAL}
    row.update(fields)
    return row


def test_the_repairable_fields_are_the_reports_text_columns() -> None:
    """Derived from the model, not listed: a column added later is repaired without anyone
    remembering this pass exists."""
    assert set(REPAIRABLE_FIELDS) == {
        "subject", "could_not", "worked_around", "would_unblock", "reported_by",
    }


class TestRepaired:
    def test_one_glued_parameter_fills_its_empty_column(self) -> None:
        plan = plan_report_repair(_report(
            could_not='I could not X</could_not>\n<parameter name="worked_around">did Y',
            would_unblock="a grant",
        ))
        assert isinstance(plan, ReportRepair)
        assert plan.after["could_not"] == "I could not X"
        assert plan.after["worked_around"] == "did Y"
        assert plan.after["would_unblock"] == "a grant"
        assert plan.before["could_not"].endswith('did Y') and plan.before["worked_around"] == ""

    def test_three_glued_and_the_reporter_the_gateway_had_filled_in(self) -> None:
        """`_speaker`: the agent's own words win when it supplies them. It did — inside another
        field — so the principal in the column is the fallback for a name that never arrived."""
        plan = plan_report_repair(_report(
            subject="while fixing a bug",
            could_not=(
                'I could not X</could_not>\n<parameter name="worked_around">did Y</worked_around>\n'
                '<parameter name="would_unblock">a grant</would_unblock>\n'
                '<parameter name="reported_by">the distill job, 2026-09-22'
            ),
        ))
        assert isinstance(plan, ReportRepair)
        assert plan.after == {
            "subject": "while fixing a bug", "could_not": "I could not X", "worked_around": "did Y",
            "would_unblock": "a grant", "reported_by": "the distill job, 2026-09-22",
        }
        assert plan.before["reported_by"] == PRINCIPAL

    def test_glued_inside_worked_around(self) -> None:
        plan = plan_report_repair(_report(
            could_not="I could not X",
            worked_around=(
                'did Y</worked_around>\n<parameter name="would_unblock">a grant</parameter>\n'
                '<parameter name="reported_by">the distill job'
            ),
        ))
        assert isinstance(plan, ReportRepair)
        assert (plan.after["worked_around"], plan.after["would_unblock"], plan.after["reported_by"]) == (
            "did Y", "a grant", "the distill job",
        )

    def test_the_subject_travelled_inside_too(self) -> None:
        plan = plan_report_repair(_report(could_not=(
            'I could not X</could_not>\n<parameter name="worked_around">did Y</worked_around>\n'
            '<parameter name="would_unblock">a grant</would_unblock>\n<parameter name="subject">the patch'
        )))
        assert isinstance(plan, ReportRepair) and plan.after["subject"] == "the patch"

    def test_a_tail_of_the_calls_own_close_is_cut(self) -> None:
        plan = plan_report_repair(_report(could_not="I could not X</could_not>\n</invoke>\n"))
        assert isinstance(plan, ReportRepair) and plan.after["could_not"] == "I could not X"


class TestTheReportsOwnColumnWins:
    """A value written inside a field that cannot land on its column — the column says otherwise,
    there is no such column, or it does not fit — is discarded into the audit row, and the field is
    cut at the glue point all the same (the owner's decision, 2026-09-23)."""

    @pytest.mark.parametrize(
        ("fields", "column", "stays", "discarded"),
        [
            ({"could_not": 'X</could_not>\n<parameter name="worked_around">did Y',
              "worked_around": "something else"},
             "worked_around", "something else", (("worked_around", "did Y"),)),
            ({"could_not": 'X</could_not>\n<parameter name="project">p1'},
             "could_not", "X", (("project", "p1"),)),
            ({"could_not": 'X</could_not>\n<parameter name="reported_by">' + "n" * 300},
             "reported_by", PRINCIPAL, (("reported_by", "n" * 300),)),
        ],
        ids=["conflict", "unknown-parameter", "too-long-for-the-column"],
    )
    def test_the_field_is_cut_and_the_value_is_discarded(
        self, fields: dict[str, str], column: str, stays: str, discarded: tuple[tuple[str, str], ...],
    ) -> None:
        plan = plan_report_repair(_report(**fields))
        assert isinstance(plan, ReportRepair), plan
        assert plan.after["could_not"] == "X" and plan.after[column] == stays
        assert plan.discarded == discarded

    def test_a_paragraph_after_the_markup_stays_in_the_field(self) -> None:
        plan = plan_report_repair(_report(
            could_not='X</could_not>\n<parameter name="worked_around">W</parameter>\n\nmore words',
        ))
        assert isinstance(plan, ReportRepair)
        assert plan.after["could_not"] == "X\n\nmore words" and plan.after["worked_around"] == "W"
        assert plan.discarded == ()

    def test_an_unclosed_value_keeps_its_paragraphs(self) -> None:
        """A report's fields are prose over paragraphs and never appended to: an unclosed value runs
        to the end of the text, blank lines and all."""
        plan = plan_report_repair(_report(
            could_not='X</could_not>\n<parameter name="worked_around">first\n\nsecond',
        ))
        assert isinstance(plan, ReportRepair) and plan.after["worked_around"] == "first\n\nsecond"


@pytest.mark.asyncio
async def test_the_start_says_what_a_column_won_over(caplog: pytest.LogCaptureFixture) -> None:
    """The decision is said where an operator reads the start, and the value is in the audit row."""
    from unittest.mock import AsyncMock, MagicMock

    from state_service import main as main_mod
    from state_service.impediment_markup_repair import ImpedimentRepairOutcome

    plan = plan_report_repair(_report(
        could_not='X</could_not>\n<parameter name="worked_around">did Y', worked_around="something else",
    ))
    assert isinstance(plan, ReportRepair)
    repo = MagicMock()
    repo.repair_impediment_markup = AsyncMock(return_value=ImpedimentRepairOutcome(repaired=(plan,)))

    with caplog.at_level("INFO", logger=main_mod.__name__):
        await main_mod._repair_impediment_markup(repo)

    assert any(
        r.levelname == "INFO" and "r-1" in r.getMessage() and "worked_around" in r.getMessage()
        for r in caplog.records
    )
    assert not any(r.levelname == "WARNING" for r in caplog.records)


class TestNothingIsLeftForAPerson:
    def test_a_field_that_fitted_its_column_still_fits(self) -> None:
        """Why no report is left: the markup taken out is always longer than the blank line that
        joins a kept paragraph back. Pinned at the edge — a `subject` exactly as long as its
        column, markup and a later paragraph included, the most a stored row can hold."""
        head = 'S</subject>\n<parameter name="could_not">C</parameter>\n\n'
        column_type = AgentImpedimentReport.__table__.columns["subject"].type
        assert isinstance(column_type, String) and column_type.length is not None
        limit = column_type.length
        plan = plan_report_repair(_report(subject=head + "w" * (limit - len(head))))
        assert isinstance(plan, ReportRepair)
        assert len(plan.after["subject"]) < limit
        assert plan.after["subject"] == "S\n\n" + "w" * (limit - len(head))


class TestNotCandidates:
    @pytest.mark.parametrize(
        "could_not",
        [
            'it answered «<knowledge count="0">No matching entries.</knowledge>» and stopped',
            "wrote into path/<session-dir>/<project> by hand",
            "no markup at all",
            # Words running on after the markup with no blank line: prose quoting a call.
            'X</could_not>\n<parameter name="worked_around">W</parameter>\nwords',
        ],
        ids=["quoted-markup", "placeholders", "plain", "words-run-on-after-the-markup"],
    )
    def test_no_plan(self, could_not: str) -> None:
        assert plan_report_repair(_report(could_not=could_not)) is None
