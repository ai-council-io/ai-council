"""A person's "not an issue" is read back beside the finding it marks (ADR-162).

The mark lives apart from the finding — the `:Finding` node is replaced by every run
that re-judges its unit, so a mark stored on it would vanish with the next push — and
the READER joins the two by fingerprint on the line. Three things can go wrong there,
and each reads as a clean answer:

    the join is not asked for      every finding arrives unmarked; the person's
                                   judgement is silently undone
    unmatched marks are not read   a finding re-raised in other words arrives unmarked
                                   and the old mark disappears with nobody told
    the marks fail to read         an empty `unmatched_dismissals` claims there are none

What the queries ASK for is pinned on their text: a fake graph returns whatever the
test puts in it, so a row carrying `dismissed_by` proves the mapping and nothing about
the projection. Whether the Cypher then joins the right nodes is decided by a real
Neo4j (`tests/integration/test_a_mark_leaves_every_reader_neo4j.py`).
"""

from __future__ import annotations

from typing import Any

from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from review_service.domain.dismissal import Dismissal
from review_service.graph_reader import (
    LIST_REVIEWED_LINES,
    READ_REVIEW_FINDINGS,
    READ_UNMATCHED_DISMISSALS,
    GraphReviewStateReader,
)
from review_service.line_findings import line_findings_match

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"
SCOPE = branch_overlay_id(PID, "repo-1", "feat/x")


class _Graph:
    """Answers each query in turn, JSON-encoding non-strings the way the RPC does."""

    def __init__(self, *answers: list[dict[str, Any]] | Exception) -> None:
        self._answers = list(answers)
        self.requests: list[QueryRequest] = []

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.requests.append(request)
        answer = self._answers.pop(0) if self._answers else []
        if isinstance(answer, Exception):
            raise answer
        return query_reply(*answer)


_STATE_ROW = {
    "incarnation": "1", "reviewed": "true", "selected": "2", "reused": "0",
    "checked": "2", "failed": "0", "waived": "0", "verdict": "covered",
}


def _finding_row(fingerprint: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "rule": "correctness", "judgement": "The command is built from input.",
        "severity": "high", "category": "correctness", "fingerprint": fingerprint,
        "title": "Shell command built from input", "places": [],
        "dismissed": False, "dismissed_by": "", "dismissed_by_name": "",
        "dismissed_at": "",
    }
    row.update(overrides)
    return row


def _mark_row(fingerprint: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "fingerprint": fingerprint, "dismissed_by": "user-7",
        "dismissed_by_name": "dev@example.com", "dismissed_at": "2026-09-24T10:00:00Z",
        "title": "Module placed at the repository root", "category": "convention",
        "severity": "medium", "file_path": "export_report.py", "line": "3",
    }
    row.update(overrides)
    return row


async def _read(*answers: list[dict[str, Any]] | Exception) -> tuple[Any, _Graph]:
    graph = _Graph(*answers)
    reader = GraphReviewStateReader(graph)  # type: ignore[arg-type]
    return await reader.read(project_id=PID, repo_id="repo-1", branch="feat/x"), graph


class TestTheQueriesAskForTheMark:
    def test_the_findings_read_joins_the_mark_by_fingerprint_on_this_line(self) -> None:
        assert ":ReviewDismissal" in READ_REVIEW_FINDINGS
        assert "line_scope: $overlay_scope" in READ_REVIEW_FINDINGS
        assert "fingerprint: f.fingerprint" in READ_REVIEW_FINDINGS
        for column in ("dismissed", "dismissed_by", "dismissed_by_name", "dismissed_at"):
            assert f"AS {column}," in READ_REVIEW_FINDINGS or f"AS {column}\n" in READ_REVIEW_FINDINGS, column

    def test_the_join_cannot_multiply_a_finding(self) -> None:
        # Two marks of one finding (a double click racing itself: MERGE without a
        # uniqueness constraint can create both) must not list the finding twice.
        assert "head(collect(d))" in READ_REVIEW_FINDINGS

    def test_the_unmatched_read_is_this_lines_marks_whose_finding_is_not_raised(self) -> None:
        assert ":ReviewDismissal {project_id: $pid, line_scope: $overlay_scope}" in (
            READ_UNMATCHED_DISMISSALS
        )
        assert "NOT EXISTS" in READ_UNMATCHED_DISMISSALS
        assert line_findings_match("f", "$overlay_scope") in READ_UNMATCHED_DISMISSALS

    def test_the_queue_leaves_a_marked_finding_out_of_the_grade_and_counts_it(self) -> None:
        assert ":ReviewDismissal" in LIST_REVIEWED_LINES
        assert "AS dismissed_count" in LIST_REVIEWED_LINES
        # The clean-line guard of the collect stays by name (see the queue test).
        assert "CASE WHEN f IS NULL THEN NULL" in LIST_REVIEWED_LINES


class TestTheReaderCarriesTheMark:
    async def test_a_marked_finding_carries_who_marked_it_and_when(self) -> None:
        answer, graph = await _read(
            [_STATE_ROW],
            [
                _finding_row(
                    "fp-marked", dismissed=True, dismissed_by="user-7",
                    dismissed_by_name="dev@example.com",
                    dismissed_at="2026-09-24T10:00:00Z",
                ),
                _finding_row("fp-open"),
            ],
            [],
        )

        assert answer.state is not None
        marked, open_finding = answer.state.findings
        assert marked.dismissal is not None
        assert (marked.dismissal.fingerprint, marked.dismissal.dismissed_by,
                marked.dismissal.dismissed_by_name, marked.dismissal.dismissed_at) == (
            "fp-marked", "user-7", "dev@example.com", "2026-09-24T10:00:00Z",
        )
        assert open_finding.dismissal is None
        # The findings read is bound to the base project as well as the line: the
        # mark lives in the BASE scope, so the query must name it.
        findings_request = graph.requests[1]
        assert findings_request.parameters["pid"] == PID
        assert findings_request.parameters["overlay_scope"] == SCOPE

    async def test_a_mark_whose_finding_is_not_raised_is_read_back_whole(self) -> None:
        answer, graph = await _read([_STATE_ROW], [_finding_row("fp-open")], [_mark_row("fp-gone")])

        assert answer.state is not None
        assert answer.state.unmatched_dismissals == (
            Dismissal(
                fingerprint="fp-gone", dismissed_by="user-7",
                dismissed_by_name="dev@example.com", dismissed_at="2026-09-24T10:00:00Z",
                title="Module placed at the repository root", category="convention",
                severity=Severity.MEDIUM, file_path="export_report.py", line=3,
            ),
        )
        unmatched_request = graph.requests[2]
        assert unmatched_request.cypher == READ_UNMATCHED_DISMISSALS
        assert unmatched_request.write is False

    async def test_marks_that_could_not_be_read_are_not_reported_as_none(self) -> None:
        answer, _ = await _read(
            [_STATE_ROW], [_finding_row("fp-open")], RuntimeError("neo4j went away"),
        )

        # An empty tuple would claim no mark lost its finding; the honest answer is
        # that which findings a person marked could not be told.
        assert answer.state is None
        assert "neo4j went away" in answer.unavailable_reason
        assert "not an issue" in answer.unavailable_reason


class TestTheQueueCountsMarksApart:
    async def test_the_marked_count_travels_beside_the_open_grade(self) -> None:
        graph = _Graph(
            [{
                "repo_id": "repo-1", "branch": "feat/x", "selected": "2", "reused": "0",
                "checked": "2", "failed": "0", "waived": "0", "verdict": "covered",
                "severities": ["high"], "dismissed_count": "1",
            }],
            [{"total": "4"}],
        )

        queue = await GraphReviewStateReader(graph).list_reviewed_lines(PID)  # type: ignore[arg-type]

        (line,) = queue.lines
        assert (line.finding_count, dict(line.by_severity), line.dismissed_count) == (
            1, {"high": 1}, 1,
        )

    async def test_a_line_whose_state_predates_the_count_reads_zero_marks(self) -> None:
        # Absent means no :ReviewDismissal matched — a count, not a failure.
        graph = _Graph(
            [{
                "repo_id": "repo-1", "branch": "feat/x", "selected": "1", "reused": "0",
                "checked": "1", "failed": "0", "waived": "0", "verdict": "covered",
                "severities": [],
            }],
            [{"total": "1"}],
        )

        queue = await GraphReviewStateReader(graph).list_reviewed_lines(PID)  # type: ignore[arg-type]

        assert queue.lines[0].dismissed_count == 0
