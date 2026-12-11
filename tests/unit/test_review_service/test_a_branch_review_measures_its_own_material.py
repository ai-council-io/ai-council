"""The road where Council names the change instead of being handed it.

Every road that existed before this one took its diff from the caller: `RunReview`
carries files and hunks in the request, `ReviewSuppliedDiff` carries a diff with no
line at all. Both are bounded by what fits in one message, and both take the
caller's word for what changed.

`ReviewBranch` takes an ADDRESS. Council measures the change itself, judges it, and
fetches the material of a finding only after there is a finding to place — which is
what lets a change of any size be reviewed at all, and what makes the run's file
list a fact rather than a claim.

## The two facts that only exist on this road

**The ends are ADOPTED, never re-derived.** review-service sends the watermark it
read from the graph, and the workflow echoes both ends back — those, not the pair
we sent, are what the file list is true of. A run that signed its units with the
ends it sent would hold two answers to one question, and the late hunk read would
stand in a tree the reviewer never saw.

CORRECTED 2026-09-11: this paragraph used to add "the watermark may be EMPTY, and
the workflow resolves what it was not given". It does not, and never did — the
prologue refuses an unresolved end as its first statement. A line with no overlay
is now refused HERE, before a run id exists for anyone to stamp a watermark on.

**Nothing is read up front.** The material of five hundred files never crosses a
hop; the identity of each unit is git's own blob sha. A run that arrived here with
hunks in hand would be the supplied road wearing this one's name.

## Where the measurement now happens

This road DISPATCHES like `RunReview` does, and the measurement is part of the
run rather than something the caller waits through — it stands up a clone, so it
is a cost of the review, not of asking for one. Only the two questions that cost
one cheap round trip each — is this deployment wired, does the graph know this
line — are answered before the handle goes back. So a test asserting anything the
measurer or the runner was given must drive the run to its end first.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from ai_council_proto.ai_council.review.v1 import (
    ReviewBranchRequest,
    ReviewRunHandle,
    ReviewRunState,
)
from ai_council_shared.agent_job_contract import REVIEW_FINDINGS_KEY, ReviewGroupInput
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_change import ReviewChangeMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from grpclib import GRPCError
from review_service.change_measurer import MeasurementOutcome, Reading
from review_service.domain.persist import StoredResult
from review_service.domain.review_settings import ReviewSettings
from review_service.domain.run import GroupJudgement
from review_service.domain.unit_identity import DiffFile, ReviewerIdentity
from review_service.graph_reader import LineIdentity
from review_service.graph_writer import StoreOutcome
from review_service.runner import Material, ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice
from .dispatched_run import completed, ended

_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge it")


# --- doubles ------------------------------------------------------------------


class _Rules:
    async def rules_for(
        self, *, project_id: str, repo_id: str, branch: str, paths: list[str],
    ) -> dict[str, Any]:
        return {}


class _Results:
    async def read_unit_results(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> dict[str, StoredResult]:
        return {}


class _Writer:
    async def store(
        self, *, project_id: str, repo_id: str, branch: str, nodes: object,
        retire: object = None,
    ) -> StoreOutcome:
        sent = list(nodes)  # type: ignore[arg-type]
        return StoreOutcome(requested=len(sent), written=len(sent))


class _Reader:
    def __init__(self, identity: LineIdentity | None = None) -> None:
        self._identity = identity or LineIdentity(
            incarnation="7", overlay_tip_sha="graph-tip", overlay_base_sha="graph-base",
        )

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> object:
        raise AssertionError("the branch road must not read state through this reader")

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> LineIdentity:
        return self._identity


class _Measurer:
    """Answers with a scripted measurement and records what it was asked.

    The OUTCOME defaults to what the real measurer derives — `reason` non-empty
    is the doer saying no — so a test that does not care cannot accidentally
    assert over a pairing the producer never makes. It can still be given
    explicitly, because the producer DOES make one pairing the derivation
    cannot: its own ceiling expiring returns a reason with UNDETERMINED, which
    is the whole subject of `test_a_measurement_nobody_refused_...` below.
    """

    def __init__(
        self,
        measurement: ReviewChangeMeasurement | None = None,
        outcome: MeasurementOutcome | None = None,
    ) -> None:
        self.measurement = measurement or ReviewChangeMeasurement(
            files=[ChangedFile(
                operation="modified", path="src/a.py",
                blob_sha="a" * 40, mode="100644",
            )],
            # The fork road (ADR-169): `base_sha` is where the branch left its base,
            # `base_line_sha` the base tip it was measured against.
            base_sha="fork-base",
            head_sha="resolved-head",
            base_line_sha="resolved-base",
        )
        self.outcome = outcome or (
            MeasurementOutcome.REFUSED
            if self.measurement.reason
            else MeasurementOutcome.MEASURED
        )
        self.asked: list[ReviewMaterialAddress] = []
        self.from_fork: list[bool] = []

    async def files(
        self, address: ReviewMaterialAddress, *, from_fork: bool = False,
    ) -> Reading[ReviewChangeMeasurement]:
        self.asked.append(address)
        self.from_fork.append(from_fork)
        return Reading(self.measurement, self.outcome)


class _Runner:
    """A stand-in for the runner, recording exactly what the run was given."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        from review_service.domain.run import Coverage, RunReport
        from review_service.runner import RunOutcome

        # Every field, because `Coverage` has no defaults for the six counts
        # and the servicer catches `Exception`: a double that raises on the way
        # out is reported as "the run failed" and every assertion in this file
        # about what REACHED the run still passes, because the recording above
        # already happened. pyright named it; nothing red did.
        return RunOutcome(
            report=RunReport(coverage=Coverage(
                selected=0, reused=0, checked=0, failed=0, waived=0,
                verdict="covered", reasons={},
            )),
            stored=StoreOutcome(requested=0, written=0),
        )


async def _clean_judge(
    groups: Sequence[ReviewGroupInput], *, address: ReviewMaterialAddress,
    rules_project_id: str = "",
) -> Sequence[GroupJudgement]:
    return [
        GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})) for _ in groups
    ]


def _servicer(
    *,
    measurer: _Measurer | None = None,
    reader: _Reader | None = None,
    runner: _Runner | None = None,
    with_runner: bool = True,
    with_measurer: bool = True,
    overlays: object | None = None,
) -> ReviewServicer:
    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        if runner is not None:
            return runner  # type: ignore[return-value]
        return ReviewRunner(
            rules=_Rules(),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=_clean_judge,
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    return ReviewServicer(
        reader=reader or _Reader(),  # type: ignore[arg-type]
        make_runner=make_runner if with_runner else None,
        measurer=(measurer or _Measurer()) if with_measurer else None,  # type: ignore[arg-type]
        overlays=overlays,  # type: ignore[arg-type]
        project_settings=NoChoice(),
    )


def _request(**overrides: object) -> ReviewBranchRequest:
    base: dict[str, object] = {
        "project_id": "pid", "repo_id": "repo",
        "branch": "feat/x",
    }
    base.update(overrides)
    return ReviewBranchRequest(**base)  # type: ignore[arg-type]


# --- the two deployment states, kept apart ------------------------------------


@pytest.mark.asyncio
async def test_an_installation_with_no_runner_says_so_rather_than_reviewing() -> None:
    answer = await _servicer(with_runner=False).review_branch(_request())

    assert isinstance(answer, ReviewRunHandle)
    assert answer.run_id == "", "nothing was started, so there is nothing to poll"
    assert "without a runner" in answer.unavailable_reason


@pytest.mark.asyncio
async def test_an_installation_that_cannot_measure_has_its_own_cause() -> None:
    """Two states, two sentences.

    A deployment with a runner and no measurer can review a diff it is HANDED and
    cannot measure a branch. Reporting that as "no runner" sends the admin to wire
    a component that is already there, and reporting it as an empty review reports
    an unmeasured branch as a clean one.
    """
    answer = await _servicer(with_measurer=False).review_branch(_request())

    assert isinstance(answer, ReviewRunHandle)
    assert answer.run_id == ""
    assert answer.unavailable_reason
    no_runner = await _servicer(with_runner=False).review_branch(_request())
    assert answer.unavailable_reason != no_runner.unavailable_reason


# --- refusals that must happen before anything is measured --------------------


@pytest.mark.asyncio
async def test_a_request_missing_part_of_its_address_is_refused_not_measured() -> None:
    """The measurement stands up a CLONE, so an unaddressable request must not
    reach it. Asserted through the measurer rather than through the status alone:
    a refusal raised after the work is done is not a refusal."""
    measurer = _Measurer()
    with pytest.raises(GRPCError):
        await _servicer(measurer=measurer).review_branch(_request(branch=""))

    assert measurer.asked == []


@pytest.mark.asyncio
async def test_a_line_the_graph_never_saw_is_not_measured() -> None:
    """Its own cause travels, and no clone is stood up for a branch we have not
    placed: the identity read is the cheap question and it comes first."""
    measurer = _Measurer()
    answer = await _servicer(
        measurer=measurer,
        reader=_Reader(LineIdentity(unknown_reason="no such branch here")),
    ).review_branch(_request())

    assert answer.unavailable_reason == "no such branch here"
    assert measurer.asked == []


# --- the measurement -----------------------------------------------------------


@pytest.mark.asyncio
async def test_the_measurement_is_asked_about_the_line_that_was_addressed() -> None:
    measurer = _Measurer()
    servicer = _servicer(measurer=measurer)
    await ended(servicer, await servicer.review_branch(_request()))

    assert len(measurer.asked) == 1
    asked = measurer.asked[0]
    assert asked.project_id == "pid"
    assert asked.repo_id == "repo"
    assert (asked.base_sha, asked.head_sha) == ("graph-base", "graph-tip")


@pytest.mark.asyncio
@pytest.mark.parametrize(("base", "tip"), [
    pytest.param("", "graph-tip", id="no overlay base — nobody analysed this line"),
    pytest.param("graph-base", "", id="no overlay tip — the sweep has not run"),
    pytest.param("", "", id="neither end on record"),
])
async def test_a_line_whose_ends_are_unresolved_is_refused_before_any_run(
    base: str, tip: str,
) -> None:
    """CORRECTED 2026-09-11. This test used to assert the opposite.

    It said an empty watermark was addressable because "the workflow resolves what
    it was not given". The workflow does no such thing — its prologue REFUSES an
    address with an unresolved end, as its first statement, and that is asserted
    against the prologue itself in
    `tests/unit/test_contracts/test_a_run_is_not_dispatched_into_a_refusal.py`.

    The old test passed because the fake measurer here answers happily: it stands
    in for the workflow and was written by the author who held the belief, so it
    could not contradict it. What the product actually did was dispatch a run, hand
    back a run id, and fail inside the prologue — while the MR sweep, seeing a run
    id, stamped the head as reviewed. An unreviewed head recorded as reviewed is
    never retried.

    So the refusal moves to where it costs nothing and can be acted on: the
    caller gets `unavailable_reason`, the sweep files it under `dispatch_refused`,
    no watermark is written, and the line is picked up on the tick after somebody
    analyses it.
    """
    measurer = _Measurer()
    servicer = _servicer(
        measurer=measurer,
        reader=_Reader(LineIdentity(
            incarnation="1", overlay_base_sha=base, overlay_tip_sha=tip,
        )),
    )
    handle = await servicer.review_branch(_request())

    assert handle.run_id == "", "a refusal must not send the caller off to poll"
    assert "analys" in handle.unavailable_reason, (
        "the sentence has to name what makes the line reviewable, because the "
        "person who reads it is the one who can run it"
    )
    assert measurer.asked == [], (
        "the whole point is that nothing is spent: the prologue would refuse "
        "this address, and that is decidable from the identity already in hand"
    )


@pytest.mark.asyncio
async def test_a_line_with_both_ends_on_record_is_measured() -> None:
    """The control for the refusal above, and it is not decoration.

    A version that refused every branch would satisfy all three cases above. This
    is the population the road exists for.
    """
    measurer = _Measurer()
    servicer = _servicer(
        measurer=measurer,
        reader=_Reader(LineIdentity(
            incarnation="1",
            overlay_base_sha="graph-base",
            overlay_tip_sha="graph-tip",
        )),
    )
    await ended(servicer, await servicer.review_branch(_request()))

    assert len(measurer.asked) == 1
    assert measurer.asked[0].project_id == "pid"


@pytest.mark.asyncio
async def test_a_measurement_that_did_not_happen_is_not_an_empty_change() -> None:
    """The tri-state, at the one hop where collapsing it reports a failed read as
    a clean review of a branch that differs by nothing."""
    measurer = _Measurer(ReviewChangeMeasurement(
        base_sha="b", head_sha="h", reason="git could not read b..h in the clone",
    ))
    servicer = _servicer(measurer=measurer)
    run = await ended(servicer, await servicer.review_branch(_request()))

    assert run.started, (
        "the refusal happened before dispatch, so it is not the measurement "
        "answering — and a caller would learn nothing about its branch"
    )
    assert run.state == ReviewRunState.FAILED
    assert run.read is not None
    assert run.read.result is None, (
        "a measurement that did not happen produced a result, and an empty one "
        "reads as a clean review of a branch that differs by nothing"
    )
    assert "git could not read b..h in the clone" in run.failure_reason


@pytest.mark.asyncio
async def test_a_measurement_nobody_refused_is_not_reported_as_a_failure() -> None:
    """The whole path, from the measurer's outcome to the state a poll reads.

    The per-layer tests each check one hop against a fake of the next, and the
    fake is written by whoever holds the belief — so this follows the outcome the
    whole way instead: measurer -> servicer -> registry -> the wire.

    The case is the live one. On 2026-09-09 a branch review answered

        {"state": "FAILED", "failure_reason": "the review run did not complete:
          reading the change outlived its 1383s ceiling ... The measurement was
          not cancelled and may still be working, ..."}

    and the Temporal execution that dispatch named COMPLETED minutes later, once
    the worker carrying it was redeployed. The text was honest; the state was a
    proven negative nobody produced.
    """
    measurer = _Measurer(
        ReviewChangeMeasurement(
            base_sha="b", head_sha="h",
            reason=(
                "reading the change outlived its 1383s ceiling. The measurement "
                "was not cancelled and may still be working"
            ),
        ),
        MeasurementOutcome.UNDETERMINED,
    )
    servicer = _servicer(measurer=measurer)
    run = await ended(servicer, await servicer.review_branch(_request()))

    assert run.state == ReviewRunState.UNDETERMINED
    assert run.state != ReviewRunState.FAILED, (
        "our own ceiling expiring was reported as the doer's negative — the "
        "exact defect measured live on 2026-09-09"
    )
    assert "may still be working" in run.failure_reason
    assert run.read is not None
    assert run.read.result is None


@pytest.mark.asyncio
async def test_a_measurement_something_refused_is_still_a_failure() -> None:
    """The control, and it is what keeps the fix from swallowing real breakage.

    Same shape of stopping, opposite claim: here the WORKFLOW answered and its
    answer was no. Without this, "map every measurement failure to UNDETERMINED"
    passes the assertion above and turns every genuine refusal into "we could not
    tell" — the same information lost, more quietly.
    """
    measurer = _Measurer(ReviewChangeMeasurement(
        base_sha="b", head_sha="h", reason="git could not read b..h in the clone",
    ))
    servicer = _servicer(measurer=measurer)
    run = await ended(servicer, await servicer.review_branch(_request()))

    assert run.state == ReviewRunState.FAILED
    assert "git could not read b..h in the clone" in run.failure_reason


@pytest.mark.asyncio
async def test_a_branch_that_differs_by_nothing_is_a_run_and_not_a_refusal() -> None:
    """The other half of the same tri-state: measured, and there was nothing."""
    measurer = _Measurer(ReviewChangeMeasurement(
        base_sha="b", head_sha="h", base_line_sha="tip",
    ))
    servicer = _servicer(measurer=measurer)

    # The control for the test above, and it has to reach COMPLETED: on the
    # dispatched road "no reason" is no longer a field a refusal could also
    # satisfy, so the state is the only thing that separates the two.
    response = await completed(servicer, await servicer.review_branch(_request()))

    assert response.coverage is not None


# --- what reaches the run -------------------------------------------------------


@pytest.mark.asyncio
async def test_the_run_is_signed_with_the_ends_the_file_list_is_true_of() -> None:
    """ADOPTED, not re-derived — and the two facts it carries are kept apart (ADR-169).

    The graph said `graph-base..graph-tip`; the workflow resolved the base LINE's tip as
    `resolved-base`, the head as `resolved-head`, and measured the branch from where it left
    that line, `fork-base`. The units are signed with the GRAPH state they were judged under
    (`resolved-base`, `resolved-head` — the overlay watermark, unchanged in meaning), and the
    material is the branch's own change from the fork. Signing with the pair we SENT would
    file verdicts under a range nobody measured; reviewing from the base tip is the
    production defect of 2026-09-25.
    """
    runner = _Runner()
    servicer = _servicer(runner=runner)
    await ended(servicer, await servicer.review_branch(_request()))

    overlay = runner.calls[0]["overlay"]
    assert (overlay.base_sha, overlay.tip_sha) == ("resolved-base", "resolved-head")
    material: Material = runner.calls[0]["material"]
    assert material.measured_from == "fork-base"


@pytest.mark.asyncio
async def test_a_merged_branch_hands_the_run_the_merge_that_took_it_in() -> None:
    """The measurement names the merge commit (`merged_at`); the run must carry it to the
    stored line, or a merged branch's review reads as a review of a line still open."""
    runner = _Runner()
    measurer = _Measurer(ReviewChangeMeasurement(
        files=[ChangedFile(operation="modified", path="src/a.py", blob_sha="a" * 40)],
        base_sha="fork-base", head_sha="resolved-head", base_line_sha="resolved-base",
        merged_at="merge-commit",
    ))
    servicer = _servicer(measurer=measurer, runner=runner)
    await ended(servicer, await servicer.review_branch(_request()))

    material: Material = runner.calls[0]["material"]
    assert (material.measured_from, material.merged_in) == ("fork-base", "merge-commit")


@pytest.mark.asyncio
async def test_the_measurement_is_asked_for_the_branch_own_change() -> None:
    measurer = _Measurer()
    servicer = _servicer(measurer=measurer)
    await ended(servicer, await servicer.review_branch(_request()))

    assert measurer.from_fork == [True]


@pytest.mark.asyncio
async def test_a_measurement_taken_without_a_fork_is_a_failure_by_name() -> None:
    """An orchestrator one release behind measures `tip..head` and echoes no base line.

    Reviewing that would be the production defect again, reported as a success: other
    people's work judged as this branch's change. So the run fails, and the sentence
    names the deployment rather than the branch.
    """
    measurer = _Measurer(ReviewChangeMeasurement(
        files=[ChangedFile(operation="modified", path="src/a.py", blob_sha="a" * 40)],
        base_sha="resolved-base", head_sha="resolved-head",
    ))
    runner = _Runner()
    servicer = _servicer(measurer=measurer, runner=runner)
    run = await ended(servicer, await servicer.review_branch(_request()))

    assert run.state == ReviewRunState.FAILED
    assert "orchestrator" in run.failure_reason
    assert runner.calls == []


@pytest.mark.asyncio
async def test_the_run_carries_no_hunks_and_gits_own_identity() -> None:
    """The whole reason this road has no size at which it stops working.

    `material_id` must be git's answer — a blob sha the run never read a line to
    obtain. A diff text here would mean the material crossed the hop after all,
    and the file list of a large change would be the payload it was designed not
    to be.
    """
    runner = _Runner()
    servicer = _servicer(runner=runner)
    await ended(servicer, await servicer.review_branch(_request()))

    material: Material = runner.calls[0]["material"]
    assert list(material.hunks) == [], (
        "the branch road fetches hunks AFTER the answers, for the groups that "
        "raised something — hunks here mean the whole change crossed the hop"
    )
    file, = material.files
    assert isinstance(file, DiffFile)
    assert file.material_id == f"{'a' * 40}\x1f100644"


@pytest.mark.asyncio
async def test_the_incarnation_is_read_and_never_taken_from_the_request() -> None:
    """The request has no field for it, and that is the design: it is a graph fact
    read at the moment it is true, not something a caller may assert."""
    runner = _Runner()
    servicer = _servicer(runner=runner)
    await ended(servicer, await servicer.review_branch(_request()))

    assert runner.calls[0]["incarnation"] == "7"


@pytest.mark.asyncio
async def test_a_run_that_raises_reports_the_cause_rather_than_nothing() -> None:
    """An empty response from a RUN reports a review that never happened as one
    that found nothing — the same discipline the supplied road already keeps."""

    class _Angry(_Runner):
        async def run(self, **kwargs: Any) -> Any:
            msg = "graph-service went away"
            raise RuntimeError(msg)

    servicer = _servicer(runner=_Angry())
    run = await ended(servicer, await servicer.review_branch(_request()))

    assert run.state == ReviewRunState.FAILED
    assert "graph-service went away" in run.failure_reason


@pytest.mark.asyncio
async def test_the_reviewer_stands_at_the_fork_not_at_the_base_line_tip() -> None:
    """Through the REAL runner: what the judge is handed is the branch's own range.

    The reviewer reads its diff out of the clone between the group's two ends, and the
    late hunk read places findings between the same two. Both must be ``fork..head``; the
    base line's tip there would show the reviewer every commit the base gained after the
    cut as this branch's work — the 270-file review of 2026-09-25.
    """
    seen: list[tuple[str, str, list[tuple[str, str]]]] = []

    async def recording_judge(
        groups: Sequence[ReviewGroupInput], *, address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        seen.append((
            address.base_sha, address.head_sha,
            [(g.base_sha, g.head_sha) for g in groups],
        ))
        return [
            GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})) for _ in groups
        ]

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=_Rules(),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=recording_judge,
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    servicer = ReviewServicer(
        reader=_Reader(),  # type: ignore[arg-type]
        make_runner=make_runner,
        measurer=_Measurer(),  # type: ignore[arg-type]
        project_settings=NoChoice(),
    )
    await completed(servicer, await servicer.review_branch(_request()))

    (base, head, groups), = seen
    assert (base, head) == ("fork-base", "resolved-head")
    assert groups and all(pair == ("fork-base", "resolved-head") for pair in groups)
