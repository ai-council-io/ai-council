"""`DismissFinding` / `RestoreFinding` and the marks on `GetReviewState`, over the wire.

The store's Cypher is pinned in `test_a_finding_is_marked_and_restored.py`; here the
RPC half — what each outcome crosses as, so the gateway's one status table maps it
for a person:

    the line's review raises no such finding   NOT_FOUND           404, reload the review
    a part of the address, or who, is missing  INVALID_ARGUMENT    400
    the project id is an overlay scope         INVALID_ARGUMENT    400
    no mark store wired                        FAILED_PRECONDITION 409
    the graph could not be reached             UNAVAILABLE         503, ask again later

`grpclib.testing.ChannelFor` runs the real client and server machinery in memory; the
store is the one double.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.review.v1 import (
    DismissFindingRequest,
    GetReviewStateRequest,
    ListReviewedLinesRequest,
    RestoreFindingRequest,
    ReviewServiceStub,
)
from ai_council_proto.ai_council.review.v1 import (
    Severity as ProtoSeverity,
)
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from grpclib import GRPCError
from grpclib.const import Status
from grpclib.testing import ChannelFor
from review_service.domain.dismissal import Dismissal
from review_service.domain.finding import ReviewFinding
from review_service.domain.reconcile import Coverage
from review_service.domain.state import (
    ReviewedLine,
    ReviewedLines,
    ReviewState,
    StateAnswer,
    listed,
    reviewed,
)
from review_service.servicer import ReviewServicer

PID = "11111111-1111-1111-1111-111111111111"
_MARK = Dismissal(
    fingerprint="fp-1", dismissed_by="user-7", dismissed_by_name="dev@example.com",
    dismissed_at="2026-09-24T10:00:00Z", title="Shell command built from input",
    category="correctness", severity=Severity.HIGH, file_path="export_report.py", line=8,
)


class _Store:
    def __init__(self, *, mark: Dismissal | None = _MARK, removed: int = 1,
                 fail: Exception | None = None) -> None:
        self._mark, self._removed, self._fail = mark, removed, fail
        self.calls: list[dict[str, str]] = []

    async def dismiss(self, **kwargs: str) -> Dismissal | None:
        self.calls.append(kwargs)
        if self._fail:
            raise self._fail
        return self._mark

    async def restore(self, **kwargs: str) -> int:
        self.calls.append(kwargs)
        if self._fail:
            raise self._fail
        return self._removed


class _Reader:
    def __init__(self, answer: StateAnswer | None = None,
                 queue: ReviewedLines | None = None) -> None:
        self._answer, self._queue = answer, queue

    async def read(self, **_: str) -> StateAnswer:
        assert self._answer is not None
        return self._answer

    async def list_reviewed_lines(self, project_id: str) -> ReviewedLines:
        assert self._queue is not None
        return self._queue


async def _call(servicer: ReviewServicer, rpc: str, request: object) -> object:
    async with ChannelFor([servicer]) as channel:
        return await getattr(ReviewServiceStub(channel), rpc)(request)


def _dismiss(**overrides: str) -> DismissFindingRequest:
    fields = {
        "project_id": PID, "repo_id": "repo-1", "branch": "feat/x", "fingerprint": "fp-1",
        "user_id": "user-7", "user_name": "dev@example.com",
    }
    fields.update(overrides)
    return DismissFindingRequest(**fields)


@pytest.mark.asyncio
async def test_a_mark_crosses_whole() -> None:
    store = _Store()
    servicer = ReviewServicer(reader=_Reader(), dismissals=store)  # type: ignore[arg-type]

    response = await _call(servicer, "dismiss_finding", _dismiss())

    mark = response.dismissal  # type: ignore[attr-defined]
    assert (mark.fingerprint, mark.dismissed_by, mark.dismissed_by_name, mark.dismissed_at,
            mark.title, mark.category, mark.severity, mark.file_path, mark.line) == (
        "fp-1", "user-7", "dev@example.com", "2026-09-24T10:00:00Z",
        "Shell command built from input", "correctness", ProtoSeverity.HIGH,
        "export_report.py", 8,
    )
    assert store.calls == [{
        "project_id": PID, "repo_id": "repo-1", "branch": "feat/x", "fingerprint": "fp-1",
        "user_id": "user-7", "user_name": "dev@example.com",
    }]


@pytest.mark.asyncio
async def test_a_finding_the_review_does_not_raise_is_not_found() -> None:
    servicer = ReviewServicer(reader=_Reader(), dismissals=_Store(mark=None))  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as caught:
        await _call(servicer, "dismiss_finding", _dismiss())

    assert caught.value.status is Status.NOT_FOUND
    assert "feat/x" in str(caught.value.message)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["repo_id", "branch", "fingerprint", "user_id"])
async def test_every_part_is_required(missing: str) -> None:
    store = _Store()
    servicer = ReviewServicer(reader=_Reader(), dismissals=store)  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as caught:
        await _call(servicer, "dismiss_finding", _dismiss(**{missing: ""}))

    assert caught.value.status is Status.INVALID_ARGUMENT
    assert missing in str(caught.value.message)
    assert store.calls == []


@pytest.mark.asyncio
async def test_an_overlay_scope_is_refused_as_a_project() -> None:
    store = _Store()
    servicer = ReviewServicer(reader=_Reader(), dismissals=store)  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as caught:
        await _call(servicer, "dismiss_finding", _dismiss(
            project_id=branch_overlay_id(PID, "repo-1", "feat/x"),
        ))

    assert caught.value.status is Status.INVALID_ARGUMENT
    assert store.calls == []


@pytest.mark.asyncio
async def test_no_store_is_a_named_precondition() -> None:
    servicer = ReviewServicer(reader=_Reader())  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as caught:
        await _call(servicer, "dismiss_finding", _dismiss())

    assert caught.value.status is Status.FAILED_PRECONDITION


@pytest.mark.asyncio
async def test_an_unreachable_graph_is_unavailable_with_its_cause() -> None:
    servicer = ReviewServicer(
        reader=_Reader(),  # type: ignore[arg-type]
        dismissals=_Store(fail=RuntimeError("graph-service is down")),
    )

    with pytest.raises(GRPCError) as caught:
        await _call(servicer, "restore_finding", RestoreFindingRequest(
            project_id=PID, repo_id="repo-1", branch="feat/x", fingerprint="fp-1",
        ))

    assert caught.value.status is Status.UNAVAILABLE
    assert "graph-service is down" in str(caught.value.message)


@pytest.mark.asyncio
async def test_a_restore_says_how_many_marks_went() -> None:
    store = _Store(removed=0)
    servicer = ReviewServicer(reader=_Reader(), dismissals=store)  # type: ignore[arg-type]

    response = await _call(servicer, "restore_finding", RestoreFindingRequest(
        project_id=PID, repo_id="repo-1", branch="feat/x", fingerprint="fp-1",
    ))

    assert response.removed == 0  # type: ignore[attr-defined]
    assert store.calls == [{
        "project_id": PID, "repo_id": "repo-1", "branch": "feat/x", "fingerprint": "fp-1",
    }]


@pytest.mark.asyncio
async def test_the_review_state_carries_the_marks_it_read() -> None:
    marked = ReviewFinding(rule="correctness", judgement="j", fingerprint="fp-1", dismissal=_MARK)
    open_finding = ReviewFinding(rule="correctness", judgement="k", fingerprint="fp-2")
    gone = Dismissal(fingerprint="fp-9", dismissed_by="user-7", dismissed_by_name="dev@example.com")
    state = ReviewState(
        coverage=Coverage(selected=1, reused=0, checked=1, failed=0, waived=0, verdict="covered", reasons={}),
        findings=(marked, open_finding), unmatched_dismissals=(gone,),
    )
    servicer = ReviewServicer(reader=_Reader(answer=reviewed(state)))  # type: ignore[arg-type]

    response = await _call(servicer, "get_review_state", GetReviewStateRequest(
        project_id=PID, repo_id="repo-1", branch="feat/x",
    ))

    first, second = response.findings  # type: ignore[attr-defined]
    assert first.dismissal is not None and first.dismissal.dismissed_by == "user-7"
    # ABSENT, never an empty message: an empty mark would read as "marked by nobody".
    assert second.dismissal is None
    assert [m.fingerprint for m in response.unmatched_dismissals] == ["fp-9"]  # type: ignore[attr-defined]
    # An ungraded snapshot stays ungraded on the wire, and an absent line stays absent.
    assert response.unmatched_dismissals[0].severity == ProtoSeverity.UNSPECIFIED  # type: ignore[attr-defined]
    assert response.unmatched_dismissals[0].line is None  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_the_queue_carries_the_marked_count() -> None:
    line = ReviewedLine(
        repo_id="repo-1", branch="feat/x",
        coverage=Coverage(selected=1, reused=0, checked=1, failed=0, waived=0, verdict="covered", reasons={}),
        finding_count=1, by_severity={"high": 1}, dismissed_count=2,
    )
    servicer = ReviewServicer(reader=_Reader(queue=listed((line,), 3)))  # type: ignore[arg-type]

    response = await _call(servicer, "list_reviewed_lines", ListReviewedLinesRequest(
        project_id=PID,
    ))

    assert response.lines[0].dismissed_count == 2  # type: ignore[attr-defined]
