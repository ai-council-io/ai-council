"""The review queue: one read, and three absences that must not look alike.

The queue is the surface a person opens to ask "what needs my attention". Its
population is the lines that CARRY review state — 2 of them against 4943
branches on the live install, measured 2026-09-02 — so it is a listing rather
than a per-branch read repeated.

Three absences travel on it, and every one of them has a plausible wrong value:

    lines == ()          nothing has been reviewed. A fact, and the ordinary
                         state of a fresh install — never a failed read.
    lines_total is None  the denominator could not be counted. NOT 0, which
                         would claim the project has no branches at all.
    finding_count == 0   this line was reviewed and nothing was raised. The
                         strongest claim the service makes, so it must not be
                         reachable from a collection the reader failed to parse.

The last one is where the interesting defect lives, and it is invisible to a
fake: `collect(coalesce(f.severity, ''))` over an OPTIONAL MATCH that found
nothing returns `['']` — ONE ungraded finding on a line that has none. Cypher
drops nulls from `collect`, but `coalesce` turns the null into `''` first. A
stub graph answers with whatever the author put in it, so no fixture can
contradict that; the assertion has to land on what the query ASKS for.
"""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from neo4j import time as neo4j_time
from review_service.domain.state import ReviewedLines, listed, unlistable
from review_service.graph_reader import (
    LIST_REVIEWED_LINES,
    GraphReviewStateReader,
    _severity_histogram,
    _wire_text,
)

from tests.graph_query_doubles import query_reply


class _Graph:
    """A graph-service stub answering each query in turn.

    Answers are a LIST because the reader makes TWO calls with different shapes
    — the listing and the count — and a stub answering both alike would let a
    reader that never counted look identical to one that did.
    """

    def __init__(self, *answers: list[dict[str, Any]] | Exception) -> None:
        self._answers = list(answers)
        self.requests: list[QueryRequest] = []

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.requests.append(request)
        answer = self._answers.pop(0) if self._answers else []
        if isinstance(answer, Exception):
            raise answer
        # Built by graph-service's own codec (ADR-218): the reader meets the wire, not a dict
        # typed here — the shape where this reader's first defect lived.
        return query_reply(*answer)


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "repo_id": "repo", "branch": "feat/x",
        "selected": "3", "reused": "0", "checked": "3", "failed": "0",
        "waived": "0", "verdict": "covered", "unmeasurable_reason": "",
        "updated_at": "2026-09-02T10:00:00Z", "severities": [],
    }
    row.update(overrides)
    return row


def _reader(*answers: list[dict[str, Any]] | Exception) -> GraphReviewStateReader:
    return GraphReviewStateReader(_Graph(*answers))  # type: ignore[arg-type]


class TestTheQueryDoesNotManufactureAFinding:
    """The one assertion a stub cannot make for us.

    A fake returns what it was given, so driving rows through it proves nothing
    about whether the QUERY invents a finding on a clean line. What can be
    checked is what the producer asks the store for — the same discipline that
    caught a paged listing which never projected `content_hash` while every
    fixture supplied it by hand.
    """

    def test_the_collected_severity_is_not_coalesced_before_the_null_is_dropped(
        self,
    ) -> None:
        collected = LIST_REVIEWED_LINES.split("collect(", 1)[1]
        assert not collected.lstrip().startswith("coalesce("), (
            "collect(coalesce(f.severity, '')) returns [''] for a line with NO "
            "findings, because coalesce turns the null into an empty string "
            "before collect can drop it — and the empty string is a real "
            "severity here (a finding nobody graded), so the queue would report "
            "one ungraded finding on every clean line"
        )

    def test_the_null_finding_is_dropped_by_name(self) -> None:
        assert "CASE WHEN f IS NULL THEN NULL" in LIST_REVIEWED_LINES

    def test_the_listing_is_scoped_to_this_project_s_overlays(self) -> None:
        # A listing that matched every :ReviewState would show one tenant's
        # lines to another. The prefix is what keeps the read inside a project.
        assert "STARTS WITH $overlay_prefix" in LIST_REVIEWED_LINES


class TestTheHistogramReadsTheWireShape:
    """The severities arrive as the list the query collected (ADR-218)."""

    def test_a_list_is_counted(self) -> None:
        assert _severity_histogram(["medium", "low", "medium"]) == {"medium": 2, "low": 1}

    def test_an_ungraded_finding_keeps_its_own_key(self) -> None:
        # The empty string is a finding nobody graded — never `info`, which is
        # the lowest grade a model can ASSIGN. Folding them would bury the
        # ungraded among the trivial on a list that sorts by grade.
        assert _severity_histogram(["", "info"]) == {"": 1, "info": 1}

    def test_an_empty_collection_is_no_findings(self) -> None:
        assert _severity_histogram([]) == {}

    def test_a_value_that_is_not_a_list_is_empty_rather_than_a_refusal(self) -> None:
        # What the map form of the reply sent: the list as its JSON text. Counting the
        # characters of that text would invent findings; nothing is counted instead.
        assert _severity_histogram('["medium"]') == {}


class TestACleanLineReportsNoFindings:
    @pytest.mark.asyncio
    async def test_a_line_with_no_findings_counts_zero(self) -> None:
        queue = await _reader([_row(severities=[])], [{"total": "12"}]).list_reviewed_lines("pid")

        assert queue.unavailable_reason == ""
        assert len(queue.lines) == 1
        assert queue.lines[0].finding_count == 0
        assert queue.lines[0].by_severity == {}

    @pytest.mark.asyncio
    async def test_a_graded_line_carries_its_grades(self) -> None:
        queue = await _reader(
            [_row(severities=["medium", "", "medium"])], [{"total": "12"}],
        ).list_reviewed_lines("pid")

        assert queue.lines[0].finding_count == 3
        assert queue.lines[0].by_severity == {"medium": 2, "": 1}


class TestTheDenominatorSaysWhenItCouldNotBeCounted:
    @pytest.mark.asyncio
    async def test_the_count_travels(self) -> None:
        queue = await _reader([_row()], [{"total": "47"}]).list_reviewed_lines("pid")

        assert queue.lines_total == 47

    @pytest.mark.asyncio
    async def test_a_failed_count_leaves_the_listing_standing(self) -> None:
        # Two reads, two questions. A failed count must not delete the listing —
        # and must not answer 0 either, which would say the project has no
        # branches while a reviewed line sits in the list.
        queue = await _reader(
            [_row()], RuntimeError("neo4j said no"),
        ).list_reviewed_lines("pid")

        assert queue.unavailable_reason == ""
        assert len(queue.lines) == 1
        assert queue.lines_total is None


class TestAFailedReadIsNotAnEmptyQueue:
    @pytest.mark.asyncio
    async def test_a_failed_listing_carries_its_cause(self) -> None:
        queue = await _reader(RuntimeError("boom")).list_reviewed_lines("pid")

        assert queue.lines == ()
        assert "boom" in queue.unavailable_reason

    @pytest.mark.asyncio
    async def test_an_empty_listing_is_a_fact_not_a_failure(self) -> None:
        # The control for the test above: without it, a reader that reported
        # every empty listing as unavailable would satisfy it perfectly.
        queue = await _reader([], [{"total": "9"}]).list_reviewed_lines("pid")

        assert queue.lines == ()
        assert queue.unavailable_reason == ""
        assert queue.lines_total == 9

    @pytest.mark.asyncio
    async def test_one_unreadable_row_refuses_the_whole_queue(self) -> None:
        # A row that quietly vanished would be indistinguishable from a line
        # nobody ever reviewed — the inversion this read side exists to stop.
        queue = await _reader(
            [_row(), _row(branch="feat/y", selected="")], [{"total": "9"}],
        ).list_reviewed_lines("pid")

        assert queue.lines == ()
        assert "unreadable" in queue.unavailable_reason


class TestTheFourthCombinationIsUnbuildable:
    def test_a_queue_cannot_be_assembled_by_hand(self) -> None:
        with pytest.raises(TypeError, match="listed"):
            ReviewedLines()

    def test_an_unreadable_queue_must_carry_a_reason(self) -> None:
        # An empty reason renders exactly as an empty queue, which is the
        # opposite claim.
        with pytest.raises(ValueError, match="reason"):
            unlistable("")

    def test_the_constructors_build_what_they_promise(self) -> None:
        assert listed((), 3).lines_total == 3
        assert unlistable("gone").unavailable_reason == "gone"


class TestATimestampArrivesAsItsIsoText:
    """Found on the live route, not by a fixture — and that is the point.

    A Neo4j `datetime` is not a JSON type. Until ADR-218 the RPC sent it as its JSON text, and
    the reader got `'"2026-09-02T06:37:50Z"'`, quotes included: a plain `str()` handed the screen
    a timestamp in quotation marks. Now graph-service's codec renders it as its ISO text, and
    the stamp below is a real `neo4j.time.DateTime` put through that codec — not a string this
    test believes the wire holds.
    """

    def test_a_plain_stamp_is_untouched(self) -> None:
        assert _wire_text("2026-09-02T06:37:50Z") == "2026-09-02T06:37:50Z"

    def test_absence_stays_absence(self) -> None:
        assert _wire_text(None) == ""
        assert _wire_text("") == ""

    @pytest.mark.asyncio
    async def test_the_reader_hands_the_screen_a_clean_stamp(self) -> None:
        stamp = neo4j_time.DateTime(2026, 9, 2, 6, 37, 50, 672_000_000, tzinfo=datetime.UTC)

        queue = await _reader([_row(updated_at=stamp)], [{"total": "70"}]).list_reviewed_lines("pid")

        assert queue.lines[0].updated_at == "2026-09-02T06:37:50.672000000+00:00"
