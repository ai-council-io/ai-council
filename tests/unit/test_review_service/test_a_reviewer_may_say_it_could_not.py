"""A unit is CHECKED only when the reviewer vouched for it — and it may say it could not.

Until 2026-09-23 one reply answered for every unit of its call with ONE outcome: a usable
reply made them all CHECKED. Under `--json-schema` a usable reply is always an object, so
a reviewer that had nothing it could judge answered `{"findings": []}` with not one word
(measured on the real worker path) and every unit it was given would have been stored as
reviewed and clean.

Now the reply declares, per file, `reviewed` or `could_not_review` (with a reason), and
the units are recorded one by one::

    reviewed           CHECKED
    could_not_review   FAILED, carrying the reviewer's own reason
    no verdict         FAILED — nothing vouched for the file
    no declarations    CHECKED as before: a reply recorded by a worker older than the
                       contract that asks for them (a v6 worker refuses to hand on an
                       answer that leaves a file undeclared, so on a current stack this
                       branch is never taken)
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDINGS_KEY,
    Declarations,
    ReviewVerdict,
)
from review_service.domain.persist import restore_results
from review_service.domain.reconcile import Ledger
from review_service.domain.reply import ReadReply, read_reply
from review_service.domain.run import GroupJudgement, run_review
from review_service.domain.turn import TurnReading, record_turn
from review_service.domain.unit_identity import DiffFile, select_units, supplied_files

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _rules,
)


def _ledger(*paths: str) -> Ledger:
    return Ledger(select_units([DiffFile(operation="modified", path=p) for p in paths]))


def _declared(*entries: tuple[str, str, str]) -> list[dict[str, str]]:
    return [
        {
            REVIEW_EXAMINED_FIELDS["file_path"]: path,
            REVIEW_EXAMINED_FIELDS["verdict"]: verdict,
            REVIEW_EXAMINED_FIELDS["reason"]: reason,
        }
        for path, verdict, reason in entries
    ]


# --- the recorder --------------------------------------------------------------


def test_each_unit_gets_the_outcome_its_verdict_names() -> None:
    ledger = _ledger("src/a.py", "src/b.py", "src/c.py")
    keys = [u.key for u in ledger.selected]
    reading = TurnReading(declarations=Declarations(
        reviewed=frozenset({"src/a.py"}),
        could_not={"src/b.py": "the diff for it is empty"},
    ))

    record_turn(ledger, keys, reply="{}", read=lambda _reply: reading)

    coverage = ledger.finalise(reach=None)
    assert (coverage.checked, coverage.failed) == (1, 2)
    reasons = " | ".join(coverage.reasons)
    assert "the diff for it is empty" in reasons, "the reviewer's own reason was lost"
    assert "no verdict" in reasons, "the undeclared file failed without saying why"


def test_a_reply_without_declarations_is_read_as_before() -> None:
    """The control: a reply from a worker older than per-file verdicts records every
    unit CHECKED, exactly as it always did. Without it the test above would pass
    against a recorder that fails everything."""
    ledger = _ledger("src/a.py", "src/b.py")
    keys = [u.key for u in ledger.selected]

    record_turn(ledger, keys, reply="{}", read=lambda _reply: TurnReading())

    assert ledger.finalise(reach=None).checked == 2


# --- the reader ----------------------------------------------------------------


def test_the_reader_carries_the_declarations_it_found() -> None:
    read = read_reply(json.dumps({
        REVIEW_FINDINGS_KEY: [],
        REVIEW_EXAMINED_KEY: _declared(
            ("src/a.py", ReviewVerdict.REVIEWED, ""),
            ("src/b.py", ReviewVerdict.COULD_NOT_REVIEW, "not in the tree"),
        ),
    }))

    assert isinstance(read, ReadReply)
    assert read.declarations is not None
    assert read.declarations.reviewed == frozenset({"src/a.py"})
    assert read.declarations.could_not == {"src/b.py": "not in the tree"}


def test_a_reply_that_declares_nothing_reads_as_no_declarations_not_as_none() -> None:
    """`None` means the array is absent (an older worker); an EMPTY array is a
    declaration that vouches for nothing. Collapsing them would read the second as
    the first — every unit CHECKED over an answer that vouched for none."""
    absent = read_reply(json.dumps({REVIEW_FINDINGS_KEY: []}))
    empty = read_reply(json.dumps({REVIEW_FINDINGS_KEY: [], REVIEW_EXAMINED_KEY: []}))

    assert isinstance(absent, ReadReply) and absent.declarations is None
    assert isinstance(empty, ReadReply) and empty.declarations is not None
    assert empty.declarations.undeclared(["src/a.py"]) == ("src/a.py",)


# --- the whole run ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_reports_the_file_its_reviewer_could_not_judge() -> None:
    """End to end through `run_review`: two files in one call, one judged and one the
    reviewer said it could not. The report must not read as 2 of 2 reviewed."""
    paths = ["svc/a.py", "svc/b.py"]
    files = [DiffFile(operation="modified", path=p) for p in paths]
    hunks = [_hunk(p) for p in paths]
    judge = _Judge(svc=GroupJudgement(reply=json.dumps({
        REVIEW_FINDINGS_KEY: [],
        REVIEW_EXAMINED_KEY: _declared(
            ("svc/a.py", ReviewVerdict.REVIEWED, ""),
            ("svc/b.py", ReviewVerdict.COULD_NOT_REVIEW, "the file is not in the checkout"),
        ),
    })))

    report = await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=_rules(*paths),
        reviewer=_REVIEWER, overlay=_OVERLAY, tree=_OVERLAY, stored={}, judge=judge,
        allow_reuse=True, units_per_call=20, whole_change=False,
    )

    assert (report.coverage.checked, report.coverage.failed) == (1, 1)
    assert any("not in the checkout" in reason for reason in report.coverage.reasons)
    stored = restore_results([node.properties for node in report.nodes])
    assert "svc/a.py" in stored, "the judged file was not stored — this check sees nothing"
    assert "svc/b.py" not in stored, (
        "a file the reviewer could not judge was stored as a verdict and would be "
        "reused as reviewed on the next run"
    )
