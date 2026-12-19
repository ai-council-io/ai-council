"""KR-16: a line nobody works on is not served — one answer to «does anybody work on this line?»
(`branches.worked_on`), read by the overlay refresh and by the knowledge review alike.

A release line is a snapshot: after its release commit nobody commits there and no agent's hook
stands on it, yet the review gave it a fifth of a day's budget (2026-10-23: 20 of 107 slots). The
project already had the answer to «is this line worked on» — the overlay refresh asks it before a
costlier job — so the review asks the same rule, with the same window, instead of a second one.

WHAT TURNS THESE RED: the activity window ignored (an old commit reads as work); an ask about the line
(``demanded_at``) not lifting it; a base line judged by its age; a merge request's line served unasked;
an unreadable commit date read as old; a line that is no live line served; `stale_overlays` or the
review keeping a copy of the rule of its own; the review's line reading not projecting a field the rule
reads; the servicer handing the review a window other than the one the overlay refresh reads.

KR-19: a line still at the tip it was first recorded at is not worked on — a release line is a snapshot
of ``stable`` with one machine commit, and that commit is its birth, not work on it. RED: the first
recorded tip not read (an unmoved line inside the window is served); an ask not lifting an unmoved line;
a line with no first tip on record read as unmoved instead of judged by its age; either reading not
projecting ``tip_first_recorded``; the branch sweep settling a line whose first tip is not on record.

KR-20: a reader on a line is the evidence of work on it — ``reader_seen_at``, stamped by the read path
(`branches.mark_reader_seen`), holds the line worked on for the same window a commit does. An ask is an
ORDER for an overlay and the build clears it; the stamp is not cleared by a build. RED: the stamp not read
(a line at its first tip that somebody reads on goes idle once its overlay is built); a stamp judged by
another window, or never aged; either reading not projecting ``reader_seen_at``; the branch sweep
comparing or writing it; the closure naming two grounds instead of three.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import SweepClaimReviewsRequest
from graph_service.config import settings
from graph_service.domain import branches, claim_reviews

pytestmark = pytest.mark.requirement("R-KR-04")

NOW = "2026-10-27T12:00:00Z"
#: A week before `NOW` — inside the shipped 30-day window.
FRESH = "2026-10-20T12:00:00Z"
#: Eight weeks before `NOW` — outside it.
OLD = "2026-09-01T12:00:00Z"
WINDOW = 30


def _line(**over: Any) -> dict[str, Any]:  # noqa: ANN401
    """A line as the review's line reading projects it (`claim_reviews.ACTIVE_LINES_CYPHER`)."""
    row: dict[str, Any] = {
        "fqn": "p::branch/r/release-x", "name": "release-x", "status": "active", "observed": "true",
        "tip_sha": "t1", "tip_committed_at": FRESH, "demanded_at": "", "merge_request": "", "is_base": False,
    }
    row.update(over)
    return row


def _worked(row: dict[str, Any], days: int = WINDOW) -> bool:
    return branches.worked_on(row, active_days=days, now=NOW)


class TestWhoWorksOnALine:
    def test_a_live_line_with_a_commit_inside_the_window_is_worked_on(self) -> None:
        assert _worked(_line()) is True

    def test_a_line_whose_last_commit_is_older_than_the_window_is_not(self) -> None:
        """The release line: its tip is the release commit, and nothing came after it."""
        assert _worked(_line(tip_committed_at=OLD)) is False

    def test_a_line_somebody_asked_about_is_worked_on_whatever_its_age(self) -> None:
        """Recency is the proxy for «somebody cares»; an ask is the evidence."""
        assert _worked(_line(tip_committed_at=OLD, demanded_at="2026-10-27T11:00:00Z")) is True

    @pytest.mark.parametrize(
        "over",
        [
            {"status": "merged"},
            {"status": "deleted"},
            {"observed": "false"},
            {"tip_sha": ""},
        ],
        ids=["merged", "deleted", "never-seen-in-a-clone", "no-commit-on-record"],
    )
    def test_a_line_that_is_no_live_line_is_not_worked_on_even_when_asked_about(self, over: dict[str, str]) -> None:
        assert _worked(_line(demanded_at="2026-10-27T11:00:00Z", **over)) is False

    @pytest.mark.parametrize("spelled", [True, "true"], ids=["projected-boolean", "stored-text"])
    def test_a_base_line_is_worked_on_however_old_its_last_commit(self, spelled: object) -> None:
        """The base graph describes it and the poller reads its commits: it is never idle. The review
        projects the flag as a boolean, the overlay reading as the stored text — both are a base."""
        assert _worked(_line(is_base=spelled, tip_committed_at=OLD)) is True

    def test_a_merge_request_s_line_waits_for_an_ask(self) -> None:
        """ADR-181: the heads of every open merge request from a fork are mirrored — ~510 on keycloak —
        and none of them is work until somebody asks."""
        assert (
            _worked(_line(merge_request="7")),
            _worked(_line(merge_request="7", demanded_at="2026-10-27T11:00:00Z")),
        ) == (False, True)

    def test_an_unreadable_commit_date_is_never_old(self) -> None:
        """Excluding a line on the strength of a fact we do not have is how a silent cap starts."""
        assert (_worked(_line(tip_committed_at="")), _worked(_line(tip_committed_at="soon"))) == (True, True)

    def test_no_window_judges_no_age(self) -> None:
        assert _worked(_line(tip_committed_at=OLD), days=0) is True


class TestALineStillAtItsFirstTipIsNotWorkedOn:
    """KR-19: the birth of a line is not work on it. A release line and a branch just cut look alike —
    one tip, the one the line appeared with — and the rule tells them apart from a line somebody works
    on by what it already reads: the tip today and the tip the branch sweep first recorded."""

    def test_a_line_still_at_the_tip_it_was_born_at_is_not_worked_on_inside_the_window(self) -> None:
        """The release line: a snapshot of ``stable`` plus one machine commit, committed days ago."""
        assert _worked(_line(tip_first_recorded="t1")) is False

    def test_a_line_that_moved_off_its_first_tip_is_worked_on(self) -> None:
        assert _worked(_line(tip_first_recorded="t0")) is True

    def test_a_line_that_moved_long_ago_is_still_judged_by_its_age(self) -> None:
        """A move is the evidence of work, the window its recency: neither alone serves a line."""
        assert _worked(_line(tip_first_recorded="t0", tip_committed_at=OLD)) is False

    def test_an_ask_serves_a_line_that_never_moved(self) -> None:
        """A developer on a branch nobody calls worked on is served at their first read — the reader's
        order (`servicer._order_overlay_for_reader`) is the ask."""
        assert _worked(_line(tip_first_recorded="t1", demanded_at="2026-10-27T11:00:00Z")) is True

    def test_no_first_tip_on_record_is_ignorance_and_the_age_decides(self) -> None:
        """A decision, pinned: only a node the writer has not touched since the rollout lacks the field,
        and «we never recorded where it was born» is not «it never moved» — the line is judged by its
        commit's age, as before KR-19, until the branch sweep records its first tip."""
        assert (_worked(_line()), _worked(_line(tip_committed_at=OLD))) == (True, False)

    @pytest.mark.parametrize("spelled", [True, "true"], ids=["projected-boolean", "stored-text"])
    def test_a_base_line_at_its_first_tip_is_worked_on(self, spelled: object) -> None:
        assert _worked(_line(is_base=spelled, tip_first_recorded="t1")) is True

    def test_a_merge_request_s_line_still_waits_for_an_ask_once_it_moved(self) -> None:
        assert (
            _worked(_line(merge_request="7", tip_first_recorded="t0")),
            _worked(_line(merge_request="7", tip_first_recorded="t1", demanded_at="2026-10-27T11:00:00Z")),
        ) == (False, True)

    def test_a_line_that_is_no_live_line_is_not_worked_on_whatever_its_first_tip(self) -> None:
        assert _worked(_line(observed="false", tip_first_recorded="t0")) is False


class TestAReaderOnTheLineIsWorkOnIt:
    """KR-20: work on a line is a person (or an agent) on it. A branch committed to and only then pushed
    is first seen with its author's work on it and reads as born there (KR-19) — and its author reads on
    it through the hooks. The read is the direct evidence; a move of the tip is the indirect one. The
    stamp is judged by the same window as the commit: one window, one rule, for both readers."""

    def test_a_reader_inside_the_window_serves_a_line_still_at_its_first_tip(self) -> None:
        """The developer's branch, pushed once with their work on it, read on through the hooks."""
        assert _worked(_line(tip_first_recorded="t1", reader_seen_at="2026-10-27T11:50:00Z")) is True

    def test_a_reader_older_than_the_window_does_not(self) -> None:
        """One read does not hold a line for ever: the window ages the stamp as it ages a commit."""
        assert _worked(_line(tip_first_recorded="t1", reader_seen_at=OLD)) is False

    def test_no_window_judges_no_age_of_the_stamp_either(self) -> None:
        """``active_days`` 0 judges no age — a stamp of any age counts, as a move of any age does."""
        assert _worked(_line(tip_first_recorded="t1", reader_seen_at=OLD), days=0) is True

    def test_a_reader_on_a_merge_request_s_line_is_its_ask(self) -> None:
        """ADR-181: such a line waits for an ask, and a read on it is one."""
        assert (
            _worked(_line(merge_request="7", tip_first_recorded="t0")),
            _worked(_line(merge_request="7", tip_first_recorded="t0", reader_seen_at=FRESH)),
        ) == (False, True)

    def test_a_reader_lifts_a_line_whose_last_commit_is_old(self) -> None:
        """The branch a reader stands on right now matters even when its last commit is months old."""
        assert _worked(_line(tip_committed_at=OLD, reader_seen_at=FRESH)) is True

    def test_an_unreadable_stamp_is_ignorance_and_serves(self) -> None:
        """The same `_older_than` the commit is judged by: a moment we cannot read never makes a line
        idle. The writer stamps `_now_iso()`, so this is a store somebody else wrote to, not a reading."""
        assert _worked(_line(tip_first_recorded="t1", reader_seen_at="soon")) is True

    @pytest.mark.parametrize(
        "over",
        [{"status": "merged"}, {"observed": "false"}, {"tip_sha": ""}],
        ids=["merged", "never-seen-in-a-clone", "no-commit-on-record"],
    )
    def test_a_reader_does_not_serve_a_line_that_is_no_live_line(self, over: dict[str, str]) -> None:
        """The writer never stamps such a line; a stamp left from before it stopped being one is no work."""
        assert _worked(_line(reader_seen_at=FRESH, tip_first_recorded="t1", **over)) is False

    @pytest.mark.parametrize("spelled", [True, "true"], ids=["projected-boolean", "stored-text"])
    def test_a_base_line_is_worked_on_with_or_without_a_reader(self, spelled: object) -> None:
        assert (
            _worked(_line(is_base=spelled, tip_committed_at=OLD)),
            _worked(_line(is_base=spelled, tip_committed_at=OLD, reader_seen_at=FRESH)),
        ) == (True, True)


class TestTheClosureSaysWhy:
    def test_the_cause_opens_as_before_so_the_panel_and_the_probes_still_count_it(self) -> None:
        """The health count reads `CAUSE_LINE_INACTIVE_OPENS`, and the deferred probe (g) of KR-16 reads
        ``STARTS WITH 'nobody works on this line'``: both must keep finding what is closed."""
        assert claim_reviews.CAUSE_LINE_INACTIVE_OPENS == "nobody works on this line — no commit inside the "

    def test_the_cause_names_every_ground(self) -> None:
        """One statement closes the tasks of every idle line and does not know which ground held for it,
        so the sentence names all three instead of inventing one: no commit inside the window, no move
        since the first recorded tip (KR-19), and nobody asked about the line or read on it inside the
        window (KR-20)."""
        cause = claim_reviews.CAUSE_LINE_INACTIVE.format(days=WINDOW)
        assert (
            "30-day activity window" in cause,
            "since the tip it was first recorded at" in cause,
            "nobody asked about it or read on it inside that window" in cause,
        ) == (True, True, True)


class TestTheBranchSweepWritesALineWhoseFirstTipIsNotOnRecord:
    """The sweep writes only the difference (ADR-105): a line created before the rollout that nothing
    else changed would never be written, and would never get its first tip, unless the field's absence is
    itself a difference."""

    @staticmethod
    def _existing(**over: object) -> dict[str, object]:
        row: dict[str, object] = {
            "name": "release-x", "status": "active", "observed": "true", "tip_sha": "t1",
            "tip_committed_at": FRESH, "parent_inferred": "true", "is_default": "false", "is_base": "false",
            "merge_request": "", "tip_first_recorded": "t1", "tip_seq": 1,
        }
        row.update(over)
        return row

    @staticmethod
    def _row(tip_sha: str = "t1") -> dict[str, Any]:
        return branches.branch_row(
            project_id="p", repo_id="r", name="release-x", tip_sha=tip_sha, tip_committed_at=FRESH,
            parent_inferred=True,
        )

    def test_a_line_with_its_first_tip_on_record_and_nothing_moved_is_settled(self) -> None:
        """The control: without it a rule that wrote every line would pass the test below."""
        assert branches.branch_is_settled(self._existing(), self._row()) is True

    def test_a_line_whose_first_tip_is_not_on_record_is_written(self) -> None:
        assert branches.branch_is_settled(self._existing(tip_first_recorded=""), self._row()) is False

    def test_a_report_that_could_not_read_the_tip_does_not_write_it_for_the_field(self) -> None:
        """The writer records a first tip only from a tip it was given; a row without one has nothing to
        record, so the missing field is no reason to write it."""
        assert branches.branch_is_settled(self._existing(tip_first_recorded=""), self._row(tip_sha="")) is True

    def test_the_sweep_s_reading_projects_the_field_it_compares(self) -> None:
        assert "tip_first_recorded" in branches.COMPARED_BRANCH_FIELDS


class TestTheBranchSweepLeavesTheReaderAlone:
    """KR-20: ``reader_seen_at`` has one writer, the read path. The branch sweep compares what it writes,
    and it does not write the stamp — so it neither compares it (a stamp would read as a difference on
    every read line, every pass) nor carries it in a row (``SET b += row.props`` would overwrite it)."""

    def test_the_sweep_does_not_compare_the_stamp(self) -> None:
        assert "reader_seen_at" not in branches.COMPARED_BRANCH_FIELDS

    def test_a_row_carries_no_stamp(self) -> None:
        row = branches.branch_row(project_id="p", repo_id="r", name="feat", tip_sha="t1")
        assert ("reader_seen_at" in row, "reader_seen_at" in row["props"]) == (False, False)

    def test_a_stamped_line_with_nothing_else_moved_is_settled(self) -> None:
        existing = TestTheBranchSweepWritesALineWhoseFirstTipIsNotOnRecord._existing()
        existing["reader_seen_at"] = FRESH
        assert branches.branch_is_settled(existing, TestTheBranchSweepWritesALineWhoseFirstTipIsNotOnRecord._row())


def _stale(name: str, committed: str) -> dict[str, str]:
    """A row of the overlay refresh's reading whose overlay was never built — work, if anybody works on it."""
    return {
        "repo_id": "r", "name": name, "tip_sha": f"head-{name}", "status": "active", "observed": "true",
        "tip_committed_at": committed, "is_base": "false",
    }


class _Rows:
    def __init__(self, rows: list[dict[str, str]]) -> None:
        self.rows = rows

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, str]]:  # noqa: ANN401
        return self.rows if "branches:stale-overlays" in cypher else []


class TestBothReadersAskTheOneRule:
    async def _report(self) -> branches.StaleOverlayReport:
        return await branches.stale_overlays(
            _Rows([_stale("fresh", FRESH), _stale("old", OLD)]),  # type: ignore[arg-type]
            "p", active_days=WINDOW, now=NOW,
        )

    async def test_the_overlay_refresh_holds_back_exactly_the_lines_nobody_works_on(self) -> None:
        """The control for the test below: the rule as written."""
        report = await self._report()
        assert ([e["name"] for e in report.entries], report.dormant) == (["fresh"], 1)

    async def test_the_overlay_refresh_asks_worked_on_and_keeps_no_copy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two copies of one rule drift in silence — each would still return an answer."""
        monkeypatch.setattr(branches, "worked_on", lambda row, **_: True)
        report = await self._report()
        assert ([e["name"] for e in report.entries], report.dormant) == (["fresh", "old"], 0)

    def test_the_review_serves_exactly_the_lines_worked_on_asks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        lines = {"p::branch/r/a": _line(fqn="p::branch/r/a"), "p::branch/r/b": _line(fqn="p::branch/r/b")}
        asked: list[tuple[str, int, str]] = []

        def ask(row: dict[str, Any], *, active_days: int, now: str) -> bool:
            asked.append((str(row["fqn"]), active_days, now))
            return row["fqn"] == "p::branch/r/b"

        monkeypatch.setattr(branches, "worked_on", ask)
        served = claim_reviews.lines_worked_on(lines, active_days=WINDOW, now=NOW)
        assert (list(served), sorted(asked)) == (
            ["p::branch/r/b"], [("p::branch/r/a", WINDOW, NOW), ("p::branch/r/b", WINDOW, NOW)],
        )


class _Recording(dict):  # type: ignore[type-arg]
    """A row that remembers which of its keys a reader asked for."""

    read: set[str]

    def get(self, key: str, default: Any = None) -> Any:  # noqa: ANN401
        type(self).read.add(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:  # noqa: ANN401
        type(self).read.add(key)
        return super().__getitem__(key)


@pytest.mark.parametrize(
    "reading",
    [claim_reviews.ACTIVE_LINES_CYPHER, branches.STALE_OVERLAYS],
    ids=["the-review-s-line-reading", "the-overlay-refresh-s-reading"],
)
def test_both_readings_project_every_field_the_rule_reads(reading: str) -> None:
    """Derived from the rule, not listed: a field `worked_on` reads and a reading does not project
    arrives as a missing key — read as «never asked about», «no commits», or «no first tip on record» —
    with no error. Both readers hand the rule their own projection, so both are held (KR-19)."""
    _Recording.read = set()
    for over in (
        {}, {"tip_committed_at": OLD}, {"demanded_at": FRESH}, {"merge_request": "7"}, {"is_base": True},
        {"status": "merged"}, {"observed": "false"}, {"tip_sha": ""}, {"tip_first_recorded": "t1"},
        {"tip_first_recorded": "t1", "reader_seen_at": FRESH},
    ):
        branches.worked_on(_Recording(_line(**over)), active_days=WINDOW, now=NOW)
    projected = set(re.findall(r"\bAS\s+(\w+)", reading))
    assert _Recording.read, "the recording saw nothing — the rule reads its row some other way"
    assert sorted(_Recording.read - projected) == []


class TestTheServiceHandsTheReviewTheRefreshWindow:
    """One window for both readers (KR-16): what `stale_overlays` is handed, the review is handed."""

    async def test_the_sweep_serves_the_lines_the_overlay_window_calls_worked_on(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from graph_service.domain import (
            claim_application,
            claim_review_calibration,
            claim_review_diagnostics,
            claim_review_queue,
            claim_revision_conflicts,
            ticket_links,
        )
        from graph_service.domain import repo_roots as repository_roots
        from graph_service.servicer import GraphServiceImpl

        seen: list[claim_reviews.Serving] = []

        async def sweep(repo: object, **kwargs: Any) -> claim_reviews.SweepReport:  # noqa: ANN401
            seen.append(kwargs["serving"])
            return claim_reviews.SweepReport()

        async def nothing(*_: Any, **__: Any) -> Any:  # noqa: ANN401
            return []

        async def none(*_: Any, **__: Any) -> Any:  # noqa: ANN401
            return claim_application.ApplicationReport(states={})

        async def zero(*_: Any, **__: Any) -> int:  # noqa: ANN401
            return 0

        monkeypatch.setattr(claim_reviews, "sweep_claim_reviews", sweep)
        monkeypatch.setattr(repository_roots, "repo_roots", nothing)
        monkeypatch.setattr(claim_review_calibration, "ensure_calibrations", nothing)
        monkeypatch.setattr(claim_review_calibration, "settle_calibrations", nothing)
        monkeypatch.setattr(claim_application, "apply_answered_reviews", none)
        monkeypatch.setattr(claim_review_queue, "reopen_instrument_failures", zero)
        monkeypatch.setattr(claim_review_diagnostics, "observe_review_queue", nothing)
        # The steps before and after the sweep read the graph this test has none of.
        monkeypatch.setattr(ticket_links, "stamp_ticket_history", nothing)
        monkeypatch.setattr(claim_revision_conflicts, "raise_revision_conflicts", nothing)

        await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
            SweepClaimReviewsRequest(project_id="p", paused=True),
        )

        assert seen == [claim_reviews.Serving(paused=True, active_days=settings.branch_overlay_active_days)]

    def test_the_shipped_window_judges_age(self) -> None:
        """The default that ships (graph-service settings; compose and `.env.example` set none) is a
        window, not 0 — with 0 no line would ever be idle, and the rule would be furniture."""
        from graph_service.config import Settings

        assert Settings().branch_overlay_active_days == WINDOW
