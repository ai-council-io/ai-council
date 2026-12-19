"""A review run stops travelling back on the connection that started it.

Three walls of one shape have now been measured on this road, each raised after
the previous one was hit: nginx's generic ``/api/`` 60 s (closed 2026-09-02 with
a scoped location), that scoped location's own 3600 s (= seven groups exactly),
and — the one that made the form the answer rather than the number — the 60 s
default on the HTTP client every MCP tool shares, which caps *any* run at 26.5x
below the SMALLEST possible review budget (``review_run_budget_seconds(1)`` is
1590 s). Raising the third would only buy the fourth: the common cause is that
the answer rides the request's own connection while the run's cost has no ceiling
(``review_run_budget_seconds`` grows with the change, without a bound).

So ``RunReview`` and ``ReviewBranch`` DISPATCH: they mint a run id, start the
work, and answer now. ``GetReviewRun`` reads the run back, and every request on
this road is short by construction.

**The discriminating input is a runner that has not finished.** Every assertion
below runs against a run blocked on an event this file controls; the synchronous
implementation cannot reach a single one of them, because it does not return
until the run does. Against a finished run the two forms are indistinguishable,
which is why no test here waits first and asserts afterwards.

**The id is minted BEFORE the work and returned synchronously**, and that is a
property, not an implementation note: an id minted at the end would travel back
in the very response the wall eats, leaving the caller with a run it cannot name
— the defect this change exists to remove, rebuilt one layer along.

**Four states, not a boolean.** "still going", "finished", "broke", and "no such
run here" send a reader to four different places, and the expensive confusion is
the last pair: a caller who reads "we do not know it" as "it never started" pays
for the whole run a second time.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Sequence
from pathlib import Path

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewRunRequest,
    ReviewActivity,
    ReviewBranchRequest,
    ReviewDiffFile,
    ReviewDiffHunk,
    ReviewRunState,
    RunReviewRequest,
    RunReviewResponse,
)
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
)
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_change import ReviewChangeMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.change_measurer import MeasurementOutcome, Reading
from review_service.domain.persist import StoredResult
from review_service.domain.review_settings import ReviewSettings
from review_service.domain.run import GroupJudgement
from review_service.domain.unit_identity import ReviewerIdentity, RuleIdentity
from review_service.graph_reader import LineIdentity
from review_service.graph_writer import StoreOutcome
from review_service.rules_reader import DeliveredRule, RuleSet
from review_service.run_journal import branch_review_journal
from review_service.run_registry import ReviewRunRegistry
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice

_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge it")


# --- doubles ------------------------------------------------------------------


class _Rules:
    async def rules_for(
        self, *, project_id: str, repo_id: str, branch: str, paths: list[str],
    ) -> dict[str, RuleSet]:
        return {
            p: RuleSet(path=p, rules=(DeliveredRule(
                identity=RuleIdentity(fqn="convention/x", content_hash="h"),
                text="a rule",
            ),))
            for p in paths
        }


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
    def __init__(self, identity: object | None = None) -> None:
        self._identity = identity if identity is not None else LineIdentity(
            incarnation="1", overlay_tip_sha="tip", overlay_base_sha="base",
        )

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> object:
        raise AssertionError("the run path must not read state through this reader")

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> object:
        return self._identity


class _Measurer:
    """The BRANCH road's material, so both dispatching roads can be driven.

    Its shape is taken from `ReviewChangeMeasurement` itself rather than invented
    here: `files` is positional, never raises, and answers with the tri-state the
    servicer branches on.
    """

    def __init__(self, measurement: ReviewChangeMeasurement | None = None) -> None:
        self.measurement = measurement or ReviewChangeMeasurement(
            files=[ChangedFile(
                operation="modified", path="src/a.py",
                blob_sha="a" * 40, mode="100644",
            )],
            base_sha="resolved-base",
            head_sha="resolved-head",
            base_line_sha="resolved-line",
        )

    async def files(
        self, address: ReviewMaterialAddress, *, from_fork: bool = False,
    ) -> Reading[ReviewChangeMeasurement]:
        return Reading(
            self.measurement,
            MeasurementOutcome.REFUSED
            if self.measurement.reason
            else MeasurementOutcome.MEASURED,
        )


class _HeldJudge:
    """A judge that stops mid-run until this test lets it finish.

    This is the whole instrument. Held, the two forms differ in the only way that
    matters — one has answered, the other has not — and against a judge that
    returns immediately they are indistinguishable.
    """

    def __init__(self) -> None:
        self.released = asyncio.Event()
        self.entered = asyncio.Event()
        self.calls = 0

    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        self.calls += 1
        self.entered.set()
        await self.released.wait()
        return [
            GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []}))
            for _ in groups
        ]


class _RaisingJudge:
    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        raise RuntimeError("temporal refused the dispatch")


def _servicer(
    *,
    judge: object,
    with_runner: bool = True,
    reader: _Reader | None = None,
    registry: ReviewRunRegistry | None = None,
) -> ReviewServicer:
    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=_Rules(),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=judge,  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    return ReviewServicer(
        project_settings=NoChoice(),
        reader=reader or _Reader(),  # type: ignore[arg-type]
        make_runner=make_runner if with_runner else None,
        measurer=_Measurer(),  # type: ignore[arg-type]
        runs=registry,
    )


def _request(**overrides: object) -> RunReviewRequest:
    base: dict[str, object] = {
        "project_id": "pid", "repo_id": "repo", "branch": "feat/x", "base_sha": "caller-base",
        "files": [ReviewDiffFile(operation="modified", path="src/a.py")],
        "hunks": [ReviewDiffHunk(
            file_path="src/a.py", new_start=1, lines=[" a", "+b"],
        )],
    }
    base.update(overrides)
    return RunReviewRequest(**base)  # type: ignore[arg-type]


async def _settle(servicer: ReviewServicer) -> None:
    """Let the dispatched task run to whatever it is currently blocked on."""
    for _ in range(50):
        await asyncio.sleep(0)


# --- the answer arrives before the run does -----------------------------------


@pytest.mark.asyncio
async def test_the_post_answers_while_the_run_is_still_going() -> None:
    """The property the synchronous form cannot have.

    A run that is HELD is the discriminating input: the old shape is still inside
    `judge` when this assertion runs, so it cannot have produced a handle at all.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    handle = await asyncio.wait_for(servicer.run_review(_request()), timeout=5)

    assert handle.state == ReviewRunState.RUNNING
    assert handle.run_id != "", (
        "the caller was handed no id, so it has a run it cannot name — "
        "which is the defect this road exists to remove"
    )
    assert handle.unavailable_reason == ""

    await _settle(servicer)
    assert judge.entered.is_set(), "the work never started"
    judge.released.set()


@pytest.mark.asyncio
async def test_the_id_exists_before_the_work_that_produces_it() -> None:
    """Minted at dispatch, not at completion.

    An id minted at the end would ride back in the response a timeout eats, and
    the caller would be left holding nothing to poll — the same loss one layer
    along. Asserting it while the judge has NOT been released is the only way to
    tell the two mintings apart.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    handle = await servicer.run_review(_request())
    await _settle(servicer)

    assert judge.entered.is_set()
    assert not judge.released.is_set()
    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id=handle.run_id),
    )
    assert read.state == ReviewRunState.RUNNING
    assert read.result is None, (
        "a run still going reported a result — a reader would act on half a review"
    )

    judge.released.set()


@pytest.mark.asyncio
async def test_the_finished_run_is_read_back_whole() -> None:
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    handle = await servicer.run_review(_request())
    await _settle(servicer)
    judge.released.set()
    await servicer.wait_for_run(handle.run_id)

    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id=handle.run_id),
    )
    assert read.state == ReviewRunState.COMPLETED
    assert read.result is not None
    assert read.result.coverage is not None
    assert (read.result.coverage.selected, read.result.coverage.checked) == (1, 1)
    assert read.result.stored is True
    assert read.failure_reason == ""


@pytest.mark.asyncio
async def test_a_run_that_broke_says_so_and_says_why() -> None:
    """FAILED carries the cause, because the caller cannot read our logs.

    The run reached no answer, so there is nothing for `result` to hold; a reader
    handed an empty result under COMPLETED would publish a clean review of a line
    nobody judged.
    """
    servicer = _servicer(judge=_RaisingJudge())

    handle = await servicer.run_review(_request())
    await servicer.wait_for_run(handle.run_id)

    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id=handle.run_id),
    )
    assert read.state == ReviewRunState.FAILED
    assert read.result is None
    assert "temporal refused the dispatch" in read.failure_reason


@pytest.mark.asyncio
async def test_an_id_nobody_dispatched_is_unknown_and_not_the_zero_value() -> None:
    """UNKNOWN is 4 in the enum, deliberately, and this is why.

    proto3's zero is what an unset field carries. Were UNKNOWN the zero, a
    response nobody filled would read as "we looked and there is no such run" —
    a confident answer produced by forgetting, and the one that sends a caller to
    pay for the whole run again.
    """
    servicer = _servicer(judge=_HeldJudge())

    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id="0" * 32),
    )

    assert read.state == ReviewRunState.UNKNOWN
    assert read.state != ReviewRunState.UNSPECIFIED, (
        "an unfilled response would be indistinguishable from this answer"
    )
    assert read.result is None


@pytest.mark.asyncio
async def test_a_run_is_not_readable_from_another_project() -> None:
    """The id is a digest, not a capability.

    The poll is project-scoped and the record carries the project it was
    dispatched under. UNKNOWN rather than a refusal: from that caller's position
    this project has no such run, and saying "forbidden" would confirm the run
    exists to somebody who may not know it.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)
    handle = await servicer.run_review(_request())
    await _settle(servicer)

    trespass = await servicer.get_review_run(
        GetReviewRunRequest(project_id="another", run_id=handle.run_id),
    )
    mine = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id=handle.run_id),
    )

    assert trespass.state == ReviewRunState.UNKNOWN
    assert mine.state == ReviewRunState.RUNNING, (
        "the control says the id is readable at all, so UNKNOWN above is the "
        "scope answering and not a broken lookup"
    )
    judge.released.set()


# --- a repeat re-attaches instead of paying the model twice --------------------


@pytest.mark.asyncio
async def test_the_same_request_while_running_re_attaches() -> None:
    """The duplication half of the wall, and the reason the id is content-derived.

    A caller whose read timed out retries. If that started a second run, every
    wall would cost a second paid pass over the same diff on top of the first —
    and the graph would hold both. Duplication is the quieter failure: loss
    leaves a hole somebody notices, a double leaves numbers that are merely
    larger.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    first = await servicer.run_review(_request())
    await _settle(servicer)
    second = await servicer.run_review(_request())
    await _settle(servicer)

    assert second.run_id == first.run_id
    assert second.state == ReviewRunState.RUNNING
    assert judge.calls == 1, f"the model was asked {judge.calls} times for one diff"

    judge.released.set()


@pytest.mark.asyncio
async def test_a_different_diff_is_a_different_run() -> None:
    """The control for the test above: the id follows the MATERIAL.

    Without this, "the same id every time" would satisfy the re-attach assertion
    and quietly answer every caller with somebody else's review.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    first = await servicer.run_review(_request())
    other = await servicer.run_review(_request(
        hunks=[ReviewDiffHunk(
            file_path="src/a.py", new_start=1, lines=[" a", "+different"],
        )],
    ))
    await _settle(servicer)

    assert other.run_id != first.run_id
    assert judge.calls == 2

    judge.released.set()


# --- a road that cannot start a run says so, and hands back nothing to poll ----


@pytest.mark.asyncio
async def test_a_deployment_with_no_runner_hands_back_no_id() -> None:
    """`run_id` is empty exactly when no run was started.

    That is the field a caller branches on. A handle carrying a reason AND an id
    would send it to poll a run that does not exist, where it would read UNKNOWN
    and conclude it had lost one.
    """
    servicer = _servicer(judge=_HeldJudge(), with_runner=False)

    handle = await servicer.run_review(_request())

    assert handle.run_id == ""
    assert handle.state == ReviewRunState.FAILED
    assert "without a runner" in handle.unavailable_reason


@pytest.mark.asyncio
async def test_a_line_the_graph_does_not_know_is_refused_at_the_post() -> None:
    """The checks that CAN answer now still answer now.

    Only the model's time moved to the background. An address the graph has never
    seen is knowable in one cheap read, and making the caller poll to learn it
    would trade a straight answer for a round trip.
    """
    unknown = LineIdentity(
        incarnation="", overlay_tip_sha="", overlay_base_sha="",
        unknown_reason="this branch has never been pushed",
    )
    servicer = _servicer(judge=_HeldJudge(), reader=_Reader(unknown))

    handle = await servicer.run_review(_request())

    assert handle.run_id == ""
    assert handle.state == ReviewRunState.FAILED
    assert handle.unavailable_reason == "this branch has never been pushed"


# --- the branch road dispatches too, through the same registry ----------------


@pytest.mark.asyncio
async def test_the_branch_road_dispatches_through_the_same_registry() -> None:
    """One mechanism for both roads that pay a model.

    They differ only in who measures the material; the wall was identical, so a
    second dispatch mechanism would be a second answer to "is this run still
    going" — and the two would drift with nothing failing.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    handle = await servicer.review_branch(ReviewBranchRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
    ))
    await _settle(servicer)

    assert handle.state == ReviewRunState.RUNNING
    assert handle.run_id != ""
    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id=handle.run_id),
    )
    assert read.state == ReviewRunState.RUNNING

    judge.released.set()


def _journal_registry(path: Path) -> ReviewRunRegistry[RunReviewResponse]:
    return ReviewRunRegistry(journal=branch_review_journal(path))


@pytest.mark.asyncio
async def test_an_interrupted_branch_run_keeps_its_id_and_reason_across_restart(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite3"
    first_registry = _journal_registry(path)
    held = _HeldJudge()
    before = _servicer(judge=held, registry=first_registry)
    branch = ReviewBranchRequest(project_id="pid", repo_id="repo", branch="feat/x")
    first, joined = await asyncio.gather(before.review_branch(branch), before.review_branch(branch))
    await asyncio.wait_for(held.entered.wait(), timeout=2)
    assert first.state == ReviewRunState.RUNNING
    assert first.run_id == joined.run_id and held.calls == 1

    try:
        # A fresh registry opens the real database while the old receipt is still RUNNING.
        journal = _journal_registry(path)
        judge = _HeldJudge()
        judge.released.set()
        after = _servicer(judge=judge, registry=journal)
        original = GetReviewRunRequest(project_id="pid", run_id=first.run_id)
        interrupted = await after.get_review_run(original)
        assert interrupted.state == ReviewRunState.UNDETERMINED
        assert "restarted" in interrupted.failure_reason
        assert interrupted.result is None
        assert (await after.get_review_run(GetReviewRunRequest(
            project_id="other-project", run_id=first.run_id,
        ))).state == ReviewRunState.UNKNOWN
        activity = await after._activity_of(project_id="pid", repo_id="repo", branch="feat/x")
        assert activity.run_id == "" and activity.incomplete_run_id == first.run_id

        second = await after.review_branch(branch)
        assert second.run_id != first.run_id
        await after.wait_for_run(second.run_id)
        new_poll = GetReviewRunRequest(project_id="pid", run_id=second.run_id)
        completed = await after.get_review_run(new_poll)
        assert completed.state == ReviewRunState.COMPLETED
        assert judge.calls == 1
        reread = _servicer(judge=judge, registry=_journal_registry(path))
        assert await reread.get_review_run(new_poll) == completed
        assert await reread.get_review_run(original) == interrupted
        activity = await reread._activity_of(project_id="pid", repo_id="repo", branch="feat/x")
        assert ReviewActivity().parse(bytes(activity)).incomplete_run_id == ""
    finally:
        held.released.set()
        await before.wait_for_run(first.run_id)
        await before.get_review_run(GetReviewRunRequest(project_id="pid", run_id=first.run_id))


@pytest.mark.asyncio
async def test_a_failed_branch_run_still_has_its_original_cause_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite3"
    before = _servicer(judge=_RaisingJudge(), registry=_journal_registry(path))
    handle = await before.review_branch(ReviewBranchRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
    ))
    await before.wait_for_run(handle.run_id)
    poll = GetReviewRunRequest(project_id="pid", run_id=handle.run_id)
    failure = await before.get_review_run(poll)
    assert failure.state == ReviewRunState.FAILED
    assert "temporal refused the dispatch" in failure.failure_reason

    after = _servicer(judge=_RaisingJudge(), registry=_journal_registry(path))
    assert await after.get_review_run(poll) == failure
    activity = await after._activity_of(project_id="pid", repo_id="repo", branch="feat/x")
    assert activity.incomplete_run_id == handle.run_id


@pytest.mark.asyncio
async def test_the_two_roads_do_not_share_an_id_for_one_address() -> None:
    """Same line, same model, two roads, two runs.

    The material is measured by different parties, so folding them onto one id
    would answer a branch review with a run over somebody's uncommitted tree.
    """
    judge = _HeldJudge()
    servicer = _servicer(judge=judge)

    supplied = await servicer.run_review(_request())
    measured = await servicer.review_branch(ReviewBranchRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
    ))
    await _settle(servicer)

    assert supplied.run_id != measured.run_id

    judge.released.set()


# --- what the registry forgets, and when --------------------------------------


@pytest.mark.asyncio
async def test_a_finished_run_is_forgotten_after_its_retention() -> None:
    """Bounded memory, and the forgetting is UNKNOWN rather than a wrong answer.

    A registry that never forgets grows with every run in a process that never
    restarts. The clock is injected because a test that slept for the retention
    would either be slow or would pin a number nobody may change.
    """
    now = [1000.0]
    registry = ReviewRunRegistry(retain_seconds=60.0, clock=lambda: now[0])
    judge = _HeldJudge()
    servicer = _servicer(judge=judge, registry=registry)

    handle = await servicer.run_review(_request())
    await _settle(servicer)
    judge.released.set()
    await servicer.wait_for_run(handle.run_id)

    scope = GetReviewRunRequest(project_id="pid", run_id=handle.run_id)
    assert (await servicer.get_review_run(scope)).state == ReviewRunState.COMPLETED

    now[0] += 61.0
    assert (await servicer.get_review_run(scope)).state == ReviewRunState.UNKNOWN


@pytest.mark.asyncio
async def test_a_run_still_going_is_never_forgotten() -> None:
    """Retention counts from the FINISH, so a long run cannot age out under itself.

    The discriminating input is a run older than the retention that has not
    finished: an implementation sweeping by start time would answer UNKNOWN about
    a run it is still executing, and the caller would pay for it again.
    """
    now = [1000.0]
    registry = ReviewRunRegistry(retain_seconds=60.0, clock=lambda: now[0])
    judge = _HeldJudge()
    servicer = _servicer(judge=judge, registry=registry)

    handle = await servicer.run_review(_request())
    await _settle(servicer)
    now[0] += 6000.0

    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id="pid", run_id=handle.run_id),
    )
    assert read.state == ReviewRunState.RUNNING

    judge.released.set()


# --- the registry's own two seams ---------------------------------------------


@pytest.mark.asyncio
async def test_a_second_project_does_not_re_attach_to_a_live_run() -> None:
    """The re-attach asks the same question the read does, and must.

    Driven at the registry rather than through the servicer because the digest
    hides the case: `project_id` is field 1 of both request messages, so two
    projects cannot produce one id today. That is a property of the PROTO, and
    this proto has already lost fields — 4, 7 and 8 of `RunReviewRequest` are
    reserved. Were `project_id` to leave it, a post from B would re-attach to
    A's live run and then read `None` from `get`: a run accepted and permanently
    unreadable by whoever asked for it.
    """
    registry: ReviewRunRegistry[str] = ReviewRunRegistry()
    held = asyncio.Event()

    async def work() -> str:
        await held.wait()
        return "done"

    mine = registry.dispatch(run_id="shared", project_id="a", work=work)
    theirs = registry.dispatch(run_id="shared", project_id="b", work=work)

    assert theirs is not mine, (
        "project b was handed project a's run, and `get` will then answer it "
        "None about a run it was told had started"
    )
    assert theirs.project_id == "b"
    assert registry.get("shared", project_id="b") is theirs

    again = registry.dispatch(run_id="shared", project_id="b", work=work)
    assert again is theirs, (
        "the control: within one project a repeat still re-attaches, so the "
        "assertion above is the project answering and not a broken re-attach"
    )

    held.set()
    await registry.wait("shared")


@pytest.mark.asyncio
async def test_a_run_that_could_not_be_started_leaves_no_record() -> None:
    """A record with no task answers RUNNING forever.

    `work()` is called at dispatch, so a callable that raises synchronously is
    the reachable form: with the record published first it stays in the map as
    RUNNING with `task=None`, `wait` returns at once, and every poll reads a run
    that never existed — the "reports a task that is not there" shape this
    module refuses a durable store for.
    """
    registry: ReviewRunRegistry[str] = ReviewRunRegistry()

    def refuses() -> Coroutine[object, object, str]:
        msg = "the loop would not take this work"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError):
        registry.dispatch(run_id="never", project_id="pid", work=refuses)

    assert registry.get("never", project_id="pid") is None, (
        "a run nothing started is readable, and it reads as still going"
    )
    await registry.wait("never")
