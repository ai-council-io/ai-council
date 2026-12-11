"""A code task waits out a quiet window after the commit that raised it (KR-6, R-KR-01).

Until KR-6 `_not_before` knew one window: the entry's own edit. «A request about code alone waits
for nothing», so a day's series of commits gave a day's series of reviews of the same entry — 30 %
of the answers over five days on stable were repeats of an entry already answered, and 43 % of the
requests went obsolete before anybody answered them (`knowledge/note/8c6efbfdb65e47c79b939ed3bda6f14c`,
the measurement of 2026-10-20).

The window is a pure function of four things, and that is what this file pins: the entry's edit, the
commit under it, the two windows, and — when the line cannot say when its code was committed — the
moment of the sweep pass itself, passed IN rather than read off the clock, so the same inputs always
give the same answer.

## What this file does NOT do

It does not prove the sweep threads the commit through to `_not_before` on a real graph, nor that
the queue declines to take a request before its time: those need Neo4j and live in
`tests/integration/test_a_moved_state_raises_one_review_neo4j.py`
(`TestACodeTaskWaitsForTheCodeWindow`).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from graph_service.domain.claim_reviews import (
    DEFAULT_CODE_QUIET_WINDOW,
    DEFAULT_QUIET_WINDOW,
    _not_before,
)

pytestmark = pytest.mark.requirement("R-KR-01")

EDITED = "2026-10-20T09:00:00+00:00"
COMMITTED = "2026-10-20T10:00:00+00:00"
SWEPT = "2026-10-20T12:00:00+00:00"
CODE_WINDOW = timedelta(hours=6)


class TestTheWindowsDecideTogether:
    def test_a_detection_with_no_code_event_waits_out_the_edit_window_alone(self) -> None:
        """What the code window changes for the old base, work that has not landed and a pair:
        nothing. They pass no code window, so the entry's own edit is the whole answer."""
        assert _not_before(EDITED, DEFAULT_QUIET_WINDOW, "", timedelta(0), SWEPT) == (
            "2026-10-20T09:10:00+00:00"
        )

    def test_a_commit_alone_waits_out_the_code_window(self) -> None:
        """The case the old code answered with "" — taken at once, and again on the next commit."""
        assert _not_before("", DEFAULT_QUIET_WINDOW, COMMITTED, CODE_WINDOW, SWEPT) == (
            "2026-10-20T16:00:00+00:00"
        )

    def test_both_wait_for_the_later_of_the_two(self) -> None:
        """A max, never a min: each window is a promise that nothing is asked before it, and the
        shorter one cannot release the longer one."""
        assert _not_before(EDITED, DEFAULT_QUIET_WINDOW, COMMITTED, CODE_WINDOW, SWEPT) == (
            "2026-10-20T16:00:00+00:00"
        )

    def test_an_edit_later_than_the_commit_decides(self) -> None:
        assert _not_before(
            "2026-10-20T23:00:00+00:00", timedelta(hours=10), COMMITTED, CODE_WINDOW, SWEPT,
        ) == "2026-10-21T09:00:00+00:00"

    def test_a_line_that_cannot_say_when_its_code_landed_waits_from_the_pass(self) -> None:
        """An overlay older than the tip has no commit time of its own (`line_checkout` answers
        ""). The pass's own stamp is the one moment it does know, and it is handed in: reading a
        clock inside would make two detections of one pass disagree."""
        assert _not_before("", DEFAULT_QUIET_WINDOW, "", CODE_WINDOW, SWEPT) == (
            "2026-10-20T18:00:00+00:00"
        )

    def test_a_code_window_of_zero_is_todays_behaviour(self) -> None:
        """0 switches the wait off — the number is the control, and there is no flag beside it."""
        assert _not_before("", DEFAULT_QUIET_WINDOW, COMMITTED, timedelta(0), SWEPT) == ""
        assert _not_before(EDITED, DEFAULT_QUIET_WINDOW, COMMITTED, timedelta(0), SWEPT) == (
            "2026-10-20T09:10:00+00:00"
        )

    def test_a_commit_nobody_can_read_falls_back_to_the_pass(self) -> None:
        assert _not_before("", DEFAULT_QUIET_WINDOW, "not a date", CODE_WINDOW, SWEPT) == (
            "2026-10-20T18:00:00+00:00"
        )

    def test_with_no_commit_and_no_stamp_nothing_is_invented(self) -> None:
        """A guess here would be a wait nobody can explain, so the answer is "no wait"."""
        assert _not_before("", DEFAULT_QUIET_WINDOW, "", CODE_WINDOW, "") == ""

    def test_a_local_moment_is_read_in_utc(self) -> None:
        assert _not_before(
            "", DEFAULT_QUIET_WINDOW, "2026-10-20T13:00:00+03:00", CODE_WINDOW, SWEPT,
        ) == "2026-10-20T16:00:00+00:00"

    def test_the_old_two_argument_call_is_unchanged(self) -> None:
        """Detections with no code event behind them — the old base, work that has not landed, a
        pair — keep calling it with two arguments and keep today's answer."""
        assert _not_before(EDITED, DEFAULT_QUIET_WINDOW) == "2026-10-20T09:10:00+00:00"
        assert _not_before("", DEFAULT_QUIET_WINDOW) == ""


class TestTheShippedWindow:
    def test_six_hours_by_default(self) -> None:
        """Measured 2026-10-20: stable's commits come in working-day groups, and the answer's p50
        is 7,6 h — six hours glues a group into one review without pushing the answer past that."""
        assert timedelta(hours=6) == DEFAULT_CODE_QUIET_WINDOW

    def test_the_edit_window_is_untouched(self) -> None:
        assert timedelta(minutes=10) == DEFAULT_QUIET_WINDOW
