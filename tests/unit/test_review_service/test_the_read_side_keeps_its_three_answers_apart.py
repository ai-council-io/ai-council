"""`GetReviewState` on the wire: three answers, and two refusals before any read.

The servicer decides nothing, so almost everything here is about what must NOT
happen to an answer on its way out:

* a failed read must not arrive as an empty findings list, which reads as
  "reviewed, nothing raised";
* an unreviewed line must not arrive as a zero-filled `Coverage`, which reads as
  "reviewed over an empty diff";
* a share that could not be computed must not arrive as `0.0`.

One note on the assertions, because it cost two red tests here and once cost the
product a dispatcher that sent every declared request through the wrong door
(AF-228): **proto enums are compared with `==`, never `is`.** betterproto stores
an ASSIGNED enum field as a raw `int` and a DEFAULTED one as the `Enum` member,
so `is` holds exactly where nobody set the field — the happy path of a test and
the empty path of production.

Each is a collapse the counts alone cannot expose, which is why the tests assert
on PRESENCE rather than on values.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.review.v1 import (
    CommentForm as ProtoCommentForm,
)
from ai_council_proto.ai_council.review.v1 import (
    GetReviewStateRequest,
)
from ai_council_proto.ai_council.review.v1 import (
    Unplaceable as ProtoUnplaceable,
)
from grpclib import GRPCError, Status
from review_service.domain.anchoring import PlacementCounts, Unplaceable
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.state import (
    ReviewedLines,
    ReviewState,
    StateAnswer,
    never_reviewed,
    reviewed,
    unavailable,
)
from review_service.domain.unit_identity import DiffFile, select_units
from review_service.graph_reader import LineIdentity
from review_service.servicer import ReviewServicer

PROJECT = "11111111-2222-3333-4444-555555555555"


class _Reader:
    """A reader that answers with whatever it was given, or raises."""

    def __init__(self, answer: StateAnswer | None = None,
                 raises: Exception | None = None) -> None:
        self._answer = answer
        self._raises = raises
        self.calls: list[tuple[str, str, str]] = []

    async def read(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> StateAnswer:
        self.calls.append((project_id, repo_id, branch))
        if self._raises is not None:
            raise self._raises
        assert self._answer is not None
        return self._answer

    async def list_reviewed_lines(self, project_id: str) -> ReviewedLines:
        """Declared because the Protocol declares it, and LOUD rather than empty.

        No test in this file asks the queue, so there is no honest answer to give.
        `listed(lines=(), lines_total=0)` would be one — and it is exactly the
        shape this module exists to keep apart from a failed read, so a double
        that quietly produced it would teach the wrong lesson from inside the
        file arguing against it.
        """
        raise AssertionError(
            f"the queue was listed for {project_id}, and this double serves the "
            "single-line read. If a test here needs the queue, give it a real "
            "answer built by listed()/unlistable() rather than an empty one",
        )

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> LineIdentity:
        """Declared to satisfy the Protocol, and it RAISES on this path.

        `GetReviewState` reports what a line's ledger already says; the line's
        incarnation and overlay watermark are what a RUN signs its units with,
        and reading them here would mean the read side had started deciding
        something. A stub returning a blank identity would let that happen in
        silence, so the double refuses instead — the read tests then go red with
        a named cause rather than passing over a widened read path.
        """
        raise AssertionError(
            "the read side must not ask for a line's identity: "
            f"{project_id}/{repo_id}/{branch}"
        )


def _request(**overrides: str) -> GetReviewStateRequest:
    fields = {"project_id": PROJECT, "repo_id": "repo-1", "branch": "feat/x"}
    fields.update(overrides)
    return GetReviewStateRequest(**fields)


def _covered_run() -> ReviewState:
    ledger = Ledger(select_units([DiffFile(operation="modified", path="a.py")]))
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    return ReviewState(coverage=ledger.finalise(reach=None))


# --- the three answers, on the wire -----------------------------------------


@pytest.mark.asyncio
async def test_a_reviewed_line_carries_coverage() -> None:
    response = await ReviewServicer(
        _Reader(reviewed(_covered_run())),
    ).get_review_state(_request())

    assert response.coverage is not None
    assert response.coverage.verdict == "covered"
    assert response.unavailable_reason == ""


@pytest.mark.asyncio
async def test_an_unreviewed_line_carries_no_coverage_and_no_reason() -> None:
    """The discriminating input against a zero-filled `Coverage`.

    An implementation building `Coverage()` here would produce `selected 0,
    verdict ""` — which a reader takes for a run over an empty diff, i.e. a
    statement that the line is clean.
    """
    response = await ReviewServicer(_Reader(never_reviewed())).get_review_state(
        _request())

    assert response.coverage is None
    assert response.findings == []
    assert response.unavailable_reason == ""


@pytest.mark.asyncio
async def test_a_failed_read_carries_a_reason_and_no_coverage() -> None:
    response = await ReviewServicer(
        _Reader(unavailable("graph-service is unreachable", transient=True)),
    ).get_review_state(_request())

    assert response.coverage is None
    assert response.findings == []
    assert "unreachable" in response.unavailable_reason


@pytest.mark.asyncio
async def test_the_two_coverage_less_answers_differ_only_by_the_reason() -> None:
    """Stated as the comparison a reader actually makes.

    If anything else differed, a surface could distinguish them by accident and
    keep working after `unavailable_reason` was dropped somewhere downstream.
    """
    unknown = await ReviewServicer(_Reader(never_reviewed())).get_review_state(
        _request())
    failed = await ReviewServicer(
        _Reader(unavailable("boom", transient=True)),
    ).get_review_state(_request())

    assert (unknown.coverage, unknown.findings) == (failed.coverage, failed.findings)
    assert unknown.unavailable_reason != failed.unavailable_reason


# --- an exception must become an answer, never an empty one -----------------


@pytest.mark.asyncio
async def test_a_reader_that_raises_produces_a_named_reason() -> None:
    """The discriminating input, and the one a happy-path suite cannot supply.

    Swallowing the exception returns an empty findings list — "reviewed, nothing
    raised" — about a read that never happened.
    """
    response = await ReviewServicer(
        _Reader(raises=ConnectionError("neo4j refused the connection")),
    ).get_review_state(_request())

    assert response.coverage is None
    assert "neo4j refused" in response.unavailable_reason


@pytest.mark.asyncio
async def test_a_reader_that_raises_does_not_reach_the_caller_as_a_transport_error(
) -> None:
    """Re-raising is the other wrong answer, and it looks more responsible.

    The caller then gets a transport failure naming grpclib, and cannot tell "the
    review state is unreadable" from "review-service is down" — one is a fact
    about this line, the other about the whole service.
    """
    servicer = ReviewServicer(_Reader(raises=RuntimeError("overlay read failed")))

    response = await servicer.get_review_state(_request())

    assert response.unavailable_reason


# --- refusals happen before anything is read --------------------------------


@pytest.mark.parametrize("missing", ["project_id", "repo_id", "branch"])
@pytest.mark.asyncio
async def test_an_incomplete_address_is_refused(missing: str) -> None:
    reader = _Reader(never_reviewed())

    with pytest.raises(GRPCError) as caught:
        await ReviewServicer(reader).get_review_state(_request(**{missing: ""}))

    assert caught.value.status is Status.INVALID_ARGUMENT
    assert missing in str(caught.value.message)
    assert reader.calls == [], "the read must not happen before the address is whole"


@pytest.mark.asyncio
async def test_an_overlay_id_from_outside_is_refused_by_shape() -> None:
    """The RBAC boundary, refused explicitly rather than by default-deny.

    A caller that can compose an overlay scope can address a line it was never
    granted. Refusing by shape names the mistake; answering with an empty result
    would say "that line has no review state", which is a different claim and a
    false one.
    """
    reader = _Reader(never_reviewed())

    with pytest.raises(GRPCError) as caught:
        await ReviewServicer(reader).get_review_state(
            _request(project_id=f"{PROJECT}::overlay/branch/repo-1/feat/x"))

    assert caught.value.status is Status.INVALID_ARGUMENT
    assert "overlay" in str(caught.value.message)
    assert reader.calls == []


@pytest.mark.asyncio
async def test_the_two_refusals_say_different_things() -> None:
    """The positive control for both refusals above.

    One message covering both would send a caller who passed an overlay id
    looking for a missing field — the fix for a defect they do not have.
    """
    with pytest.raises(GRPCError) as blank:
        await ReviewServicer(_Reader(never_reviewed())).get_review_state(
            _request(branch=""))
    with pytest.raises(GRPCError) as overlay:
        await ReviewServicer(_Reader(never_reviewed())).get_review_state(
            _request(project_id=f"{PROJECT}::overlay/branch/r/b"))

    assert str(blank.value.message) != str(overlay.value.message)


@pytest.mark.asyncio
async def test_a_whole_address_reaches_the_reader_unchanged() -> None:
    """The positive control for the refusals: an implementation refusing
    everything would satisfy every test above."""
    reader = _Reader(never_reviewed())

    await ReviewServicer(reader).get_review_state(_request())

    assert reader.calls == [(PROJECT, "repo-1", "feat/x")]


# --- absences survive the mapping -------------------------------------------


@pytest.mark.asyncio
async def test_a_share_over_an_empty_denominator_arrives_absent() -> None:
    """`rate`, `lone_share` and `placed_share` are all `None` here, and proto3
    would render a bare `double` as `0.0` — "nothing was covered", "nothing was
    reviewed alone", "nothing could be placed". Three measurements out of three
    gaps."""
    response = await ReviewServicer(
        _Reader(reviewed(ReviewState(coverage=Ledger(()).finalise(reach=None)))),
    ).get_review_state(_request())

    assert response.coverage is not None
    assert response.coverage.rate is None
    assert response.grouping.lone_share is None
    assert response.placement.placed_share is None


@pytest.mark.asyncio
async def test_a_computed_share_survives_the_mapping() -> None:
    """The positive control: an implementation that dropped every share would
    satisfy the test above."""
    ledger = Ledger(select_units([
        DiffFile(operation="modified", path=f"f{i}.py") for i in range(4)]))
    for unit in ledger.selected[:3]:
        ledger.record(unit.key, Outcome.CHECKED)

    response = await ReviewServicer(
        _Reader(reviewed(ReviewState(coverage=ledger.finalise(reach=None)))),
    ).get_review_state(_request())

    assert response.coverage is not None
    assert response.coverage.rate == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_unplaceable_causes_travel_apart_not_as_one_bucket() -> None:
    """"Not in the diff" reads as probably wrong; "only on the removed side"
    reads as probably right with nowhere to attach. One count for both tells
    half the readers the opposite of the truth."""
    placement = PlacementCounts(
        placed=1, unplaced=3,
        by_cause={Unplaceable.NOT_IN_DIFF: 2, Unplaceable.ONLY_REMOVED: 1},
    )
    response = await ReviewServicer(
        _Reader(reviewed(ReviewState(
            coverage=Ledger(()).finalise(reach=None), placement=placement))),
    ).get_review_state(_request())

    by_cause = {c.cause: c.count for c in response.placement.by_cause}
    assert by_cause == {
        ProtoUnplaceable.NOT_IN_DIFF: 2, ProtoUnplaceable.ONLY_REMOVED: 1}


@pytest.mark.asyncio
async def test_a_finding_carries_its_places() -> None:
    finding = ReviewFinding(
        rule="convention/no-smart-gateway",
        judgement="reaches the database directly",
        places=(Place(file_path="api/main.py", line=40),),
    )
    response = await ReviewServicer(
        _Reader(reviewed(ReviewState(
            coverage=Ledger(()).finalise(reach=None), findings=(finding,)))),
    ).get_review_state(_request())

    [wire] = response.findings
    assert wire.judgement == "reaches the database directly"
    assert [(p.file_path, p.line) for p in wire.places] == [("api/main.py", 40)]
    assert wire.unplaceable == ProtoUnplaceable.UNSPECIFIED
    assert wire.comment_form == ProtoCommentForm.INLINE


@pytest.mark.asyncio
async def test_a_finding_with_no_place_crosses_the_wire_with_its_cause() -> None:
    """The cause AND its sentence, both from the domain (ADR-171). The page prints the
    sentence and never composes one of its own, so a stored finding that crossed as
    UNSPECIFIED — every one did until the read kept the cause — could only be guessed at."""
    removed = ReviewFinding(
        rule="r", judgement="the check this line removed is still needed",
        places=(), unplaceable=Unplaceable.ONLY_REMOVED,
    )
    response = await ReviewServicer(
        _Reader(reviewed(ReviewState(
            coverage=Ledger(()).finalise(reach=None), findings=(removed,)))),
    ).get_review_state(_request())

    [wire] = response.findings
    assert wire.places == []
    assert wire.unplaceable == ProtoUnplaceable.ONLY_REMOVED
    assert wire.not_on_a_line_because == Unplaceable.ONLY_REMOVED.value
    assert wire.comment_form == ProtoCommentForm.GENERAL
