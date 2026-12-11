"""Marking a finding "not an issue" and taking the mark back (ADR-162).

Three properties of the write, each a way the mark could lie:

* **Only a finding the line's review raises can be marked.** A page opened before a
  newer run could otherwise mark a finding that run replaced, and the mark would sit
  on the line as "unmatched" from the moment it was made. The check and the write are
  ONE statement — a read followed by a write would race the run that retires findings.
* **A second mark changes nothing.** `ON CREATE SET`: whoever marked it first stays
  the one who marked it, and a double click cannot move the time.
* **The mark lives in the BASE scope, keyed by the line.** An overlay's nodes are torn
  down with it and replaced by every run; the mark must outlive both.

The Cypher's effect is decided by a real Neo4j in
`tests/integration/test_a_mark_leaves_every_reader_neo4j.py`; here the request is
pinned — what is sent, in which access mode, bound to which project.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from review_service.dismissals import (
    DISMISS_FINDING,
    RESTORE_FINDING,
    GraphReviewDismissals,
)
from review_service.domain.dismissal import Dismissal
from review_service.line_findings import line_findings_match

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"
SCOPE = branch_overlay_id(PID, "repo-1", "feat/x")
_LINE = {"project_id": PID, "repo_id": "repo-1", "branch": "feat/x"}


class _Graph:
    def __init__(self, *answers: list[dict[str, Any]] | Exception) -> None:
        self._answers = list(answers)
        self.requests: list[QueryRequest] = []

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.requests.append(request)
        answer = self._answers.pop(0) if self._answers else []
        if isinstance(answer, Exception):
            raise answer
        return query_reply(*answer)


_STORED = {
    "fingerprint": "fp-1", "dismissed_by": "user-7", "dismissed_by_name": "dev@example.com",
    "dismissed_at": "2026-09-24T10:00:00Z", "title": "Shell command built from input",
    "category": "correctness", "severity": "high", "file_path": "export_report.py",
    "line": "8",
}


class TestTheWrite:
    def test_the_finding_is_matched_on_the_line_before_the_mark_is_merged(self) -> None:
        match_at = DISMISS_FINDING.index(line_findings_match("f", "$overlay_scope"))
        merge_at = DISMISS_FINDING.index("MERGE (d:ReviewDismissal")
        assert match_at < merge_at
        assert "f.fingerprint = $fingerprint" in DISMISS_FINDING[:merge_at]

    def test_the_mark_is_keyed_by_line_and_fingerprint_in_the_base_scope(self) -> None:
        assert (
            "MERGE (d:ReviewDismissal {project_id: $pid, line_scope: $overlay_scope, "
            "fingerprint: $fingerprint})"
        ) in " ".join(DISMISS_FINDING.split())

    def test_a_second_mark_keeps_the_first(self) -> None:
        assert "ON CREATE SET" in DISMISS_FINDING
        assert " SET d." not in DISMISS_FINDING.split("ON CREATE SET", 1)[0]

    def test_it_is_an_entity_from_birth(self) -> None:
        # Kept off :Entity once, so a person's judgement would not surface where code does.
        # That held only until graph-service next started — its start labels every node
        # :Entity — and meanwhile the mark was invisible to reads through Entity(project_id)
        # (ADR-117) and to the project purge (ADR-180), so it could outlive its project.
        # A reader that must not show it filters by label.
        assert "SET d:Entity" in DISMISS_FINDING

    async def test_the_request_is_a_write_bound_to_the_project_and_the_line(self) -> None:
        graph = _Graph([_STORED])

        await GraphReviewDismissals(graph).dismiss(  # type: ignore[arg-type]
            **_LINE, fingerprint="fp-1", user_id="user-7", user_name="dev@example.com",
        )

        (request,) = graph.requests
        assert request.write is True
        assert request.project_id == PID
        assert request.parameters == {
            "pid": PID, "overlay_scope": SCOPE, "repo_id": "repo-1", "branch": "feat/x",
            "fingerprint": "fp-1", "user_id": "user-7", "user_name": "dev@example.com",
        }

    async def test_the_stored_mark_is_answered_whole(self) -> None:
        graph = _Graph([_STORED])

        mark = await GraphReviewDismissals(graph).dismiss(  # type: ignore[arg-type]
            **_LINE, fingerprint="fp-1", user_id="user-9", user_name="late@example.com",
        )

        # The STORED author, not the caller: the finding was already marked.
        assert mark == Dismissal(
            fingerprint="fp-1", dismissed_by="user-7", dismissed_by_name="dev@example.com",
            dismissed_at="2026-09-24T10:00:00Z", title="Shell command built from input",
            category="correctness", severity=Severity.HIGH, file_path="export_report.py",
            line=8,
        )

    async def test_no_such_finding_on_the_line_is_answered_as_none(self) -> None:
        graph = _Graph([])

        mark = await GraphReviewDismissals(graph).dismiss(  # type: ignore[arg-type]
            **_LINE, fingerprint="fp-gone", user_id="user-7", user_name="dev@example.com",
        )

        assert mark is None

    async def test_a_failed_write_raises_rather_than_answering_none(self) -> None:
        # None means "the review raises no such finding"; a transport failure must
        # not be read as that.
        graph = _Graph(RuntimeError("graph-service unreachable"))

        with pytest.raises(RuntimeError, match="unreachable"):
            await GraphReviewDismissals(graph).dismiss(  # type: ignore[arg-type]
                **_LINE, fingerprint="fp-1", user_id="user-7", user_name="dev@example.com",
            )


class TestTheRestore:
    def test_every_mark_of_the_finding_on_the_line_is_removed(self) -> None:
        assert (
            "MATCH (d:ReviewDismissal {project_id: $pid, line_scope: $overlay_scope, "
            "fingerprint: $fingerprint})"
        ) in " ".join(RESTORE_FINDING.split())
        assert "DETACH DELETE d" in RESTORE_FINDING

    async def test_it_answers_how_many_marks_went(self) -> None:
        graph = _Graph([{"removed": 1}])

        removed = await GraphReviewDismissals(graph).restore(  # type: ignore[arg-type]
            **_LINE, fingerprint="fp-1",
        )

        assert removed == 1
        (request,) = graph.requests
        assert request.write is True
        assert request.parameters == {"pid": PID, "overlay_scope": SCOPE, "fingerprint": "fp-1"}

    async def test_nothing_to_restore_is_zero_not_an_error(self) -> None:
        graph = _Graph([{"removed": 0}])

        assert await GraphReviewDismissals(graph).restore(  # type: ignore[arg-type]
            **_LINE, fingerprint="fp-1",
        ) == 0
