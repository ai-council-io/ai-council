"""The dispatcher, on the inputs where losing a group and recording one diverge.

`ReviewGroupsWorkflow` exists for one property: a group that fails must come back
as an OUTCOME rather than take the run with it. Every test here is an input on
which a plausible wrong implementation — a bare `gather`, a sequential loop, a
raise — answers differently.

The pairing matters. A workflow that simply returned every reply passes the happy
case and fails only when a sibling raises; a workflow that swallowed failures
without naming them passes that too, and fails only when the reason is READ. Both
shapes are exercised.

## Two workers, because the dispatch crosses a queue

The activity is dispatched onto ``ai-council-agent-jobs`` — the HOST worker's own
queue, never the orchestrator's — so the fixture runs a second worker there. A
single-worker fixture would have passed against a workflow that dropped the
`task_queue` argument entirely, which is the defect ADR-055 records: on a shared
queue the host worker steals sibling activities it does not have.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from ai_council_shared.agent_budgets import (
    REVIEW_CALLS_IN_FLIGHT,
    REVIEW_GROUP_BUDGET_SECONDS,
    REVIEW_GROUP_TOTAL_SECONDS,
)
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_QUEUE,
    ReviewGroupInput,
    ReviewUnitInput,
)
from orchestrator_service.workflows import out_of_band, review_groups
from orchestrator_service.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewGroupsWorkflow,
    unreached_group_reason,
)
from temporalio import activity
from temporalio.exceptions import ActivityError, TimeoutType
from temporalio.exceptions import TimeoutError as TemporalTimeoutError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-review-groups"

#: anchor -> what the mock activity does with it.
_SCRIPT: dict[str, str] = {}
#: Anchors seen, in arrival order, and how many ran at once.
_seen: list[str] = []
#: anchor -> the rules the ACTIVITY was handed. Read off the job the host worker
#: actually receives, because the whole question on the hoist axis is what
#: arrives at the far end, not what the workflow was sent.
_rules_seen: dict[str, list[str]] = {}
_in_flight = 0
_peak_in_flight = 0

#: Long enough that concurrent passes overlap and short enough that twenty of
#: them cost a tenth of a second. Activity sleeps are REAL time — the
#: time-skipping server advances workflow timers, not an activity's own clock.
_PASS_DURATION_S = 0.05


@activity.defn(name="run_review_group")
async def mock_run_review_group(job: ReviewGroupInput) -> str:
    global _in_flight, _peak_in_flight
    _in_flight += 1
    _peak_in_flight = max(_peak_in_flight, _in_flight)
    try:
        _seen.append(job.anchor)
        _rules_seen[job.anchor] = list(job.rules)
        # A real pass takes time, and the length of this sleep is the whole of the
        # concurrency measurement. `sleep(0)` yields once and resumes immediately,
        # so each activity finished before the next was delivered and the peak read
        # 1 whatever the workflow did — an instrument that gave the same answer to
        # a parallel implementation and a sequential one. Measured: it reported 1
        # against the parallel code below.
        await asyncio.sleep(_PASS_DURATION_S)
        scripted = _SCRIPT.get(job.anchor, "")
        if scripted.startswith("raise:"):
            raise RuntimeError(scripted.removeprefix("raise:"))
        return scripted or f"reply for {job.anchor}"
    finally:
        _in_flight -= 1


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _peak_in_flight, _in_flight
    _SCRIPT.clear()
    _seen.clear()
    _rules_seen.clear()
    _in_flight = 0
    _peak_in_flight = 0


def _group(anchor: str) -> ReviewGroupInput:
    return ReviewGroupInput(
        anchor=anchor,
        units=[ReviewUnitInput(
            # hunks is the diff TEXT, not a list of them — read off the
            # contract rather than assumed, because a fixture that invents the
            # shape tests the author's belief instead of the producer.
            path=f"{anchor}/a.py", operation="modified", hunks="@@ -1 +1 @@",
        )],
        rules=["a rule"],
    )


async def _run(
    env: WorkflowEnvironment, groups: list[ReviewGroupInput],
    *, shared_rules: list[str] | None = None,
) -> list[ReviewGroupOutcome]:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    orchestrator = Worker(
        env.client, task_queue=QUEUE, workflows=[ReviewGroupsWorkflow],
    )
    host = Worker(
        env.client, task_queue=AGENT_JOB_QUEUE,
        activities=[mock_run_review_group],
    )
    tasks = [asyncio.create_task(_serve(w)) for w in (orchestrator, host)]
    try:
        return await env.client.execute_workflow(
            ReviewGroupsWorkflow.run,
            ReviewGroupsInput(
                groups=groups, shared_rules=list(shared_rules or []),
            ),
            id=f"test-review-groups-{len(groups)}-{len(shared_rules or [])}",
            task_queue=QUEUE,
        )
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# --- the load-bearing property -----------------------------------------------


@pytest.mark.asyncio
async def test_one_failed_group_does_not_lose_the_others() -> None:
    """The discriminating input, and the reason this workflow exists.

    A bare `asyncio.gather` cancels every sibling still in flight the moment one
    raises, and a workflow that let the exception out would end the run — so the
    ledger would sweep every OTHER group's units into `failed` with no reason of
    their own, and coverage would report a number that is true about the run and
    false about every unit in it.
    """
    _SCRIPT["b"] = "raise:the model refused to judge this group"

    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(env, [_group("a"), _group("b"), _group("c")])

    assert [o.anchor for o in outcomes] == ["a", "b", "c"]
    assert outcomes[0].reviewed and outcomes[2].reviewed
    assert outcomes[0].reply == "reply for a"
    assert outcomes[2].reply == "reply for c"
    assert not outcomes[1].reviewed
    assert outcomes[1].reply == ""


@pytest.mark.asyncio
async def test_the_activity_s_own_sentence_survives_to_the_outcome() -> None:
    """Not Temporal's wrapper.

    `str(ActivityError)` reads "Activity task failed" — the string whoever opens
    the coverage report would be given as the cause of four unreviewed files.
    """
    _SCRIPT["a"] = "raise:the reply was not a finding list"

    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(env, [_group("a")])

    assert "the reply was not a finding list" in outcomes[0].reason
    assert "Activity task failed" not in outcomes[0].reason


@pytest.mark.asyncio
async def test_every_group_comes_back_exactly_once_and_in_order() -> None:
    """The caller maps outcomes onto groups POSITIONALLY.

    A dropped or reordered entry would shift every reply onto the wrong units —
    findings recorded against files nobody reviewed, with nothing anywhere
    reporting it.
    """
    anchors = [f"pkg{i}" for i in range(20)]
    _SCRIPT["pkg7"] = "raise:boom"

    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(env, [_group(a) for a in anchors])

    assert [o.anchor for o in outcomes] == anchors
    assert sorted(_seen) == sorted(anchors), "a group was never dispatched"
    assert len(_seen) == len(anchors), "a group was dispatched twice"


@pytest.mark.asyncio
async def test_nothing_to_review_dispatches_nothing() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(env, [])

    assert outcomes == []
    assert _seen == []


# --- the fan-out is bounded --------------------------------------------------


@pytest.mark.asyncio
async def test_the_groups_of_a_wave_run_at_once() -> None:
    """Sequential dispatch would make the independence of the units worthless —
    a run would cost the sum of its groups instead of the slowest one."""
    anchors = [f"pkg{i}" for i in range(20)]

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await _run(env, [_group(a) for a in anchors])

    assert _peak_in_flight > 1, (
        "the groups ran one at a time, so their independence bought nothing"
    )


@pytest.mark.asyncio
async def test_the_fan_out_is_bounded_read_off_the_workflow_s_own_commands() -> None:
    """Counted in the HISTORY, not by watching the activities overlap.

    The obvious instrument — peak concurrent activities in the mock — cannot see
    this, and it was measured failing to: with the bound raised to 10 000 the peak
    still read at most 16, because the WORKER's own poller delivers tasks in
    batches. That reading is a statement about the worker, so it gave the same
    answer to a bounded implementation and an unbounded one.

    The workflow's commands are the actual property. A bounded run schedules one
    wave, waits for all of it, and only then schedules the next; an unbounded one
    schedules every group before a single result arrives. So the discriminator is
    how many ``ActivityTaskScheduled`` events precede the first completion.

    Why the bound must exist at all: Temporal caps the pending activities on one
    workflow, so an unbounded fan-out over a large change is not slow — it fails.
    """
    wave = REVIEW_CALLS_IN_FLIGHT
    anchors = [f"pkg{i}" for i in range(wave * 2 + 3)]

    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        workers = [
            Worker(env.client, task_queue=QUEUE, workflows=[ReviewGroupsWorkflow]),
            Worker(
                env.client, task_queue=AGENT_JOB_QUEUE,
                activities=[mock_run_review_group],
            ),
        ]
        tasks = [asyncio.create_task(_serve(w)) for w in workers]
        try:
            handle = await env.client.start_workflow(
                ReviewGroupsWorkflow.run,
                ReviewGroupsInput(groups=[_group(a) for a in anchors]),
                id="test-review-groups-bounded",
                task_queue=QUEUE,
            )
            await handle.result()
            events = [e async for e in handle.fetch_history_events()]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    scheduled_before_first_completion = 0
    for event in events:
        if event.HasField("activity_task_completed_event_attributes"):
            break
        if event.HasField("activity_task_scheduled_event_attributes"):
            scheduled_before_first_completion += 1

    assert scheduled_before_first_completion == wave, (
        f"{scheduled_before_first_completion} activities were scheduled before "
        f"any completed, against a wave of {wave} — the fan-out is not bounded, "
        f"and Temporal caps the pending activities on one workflow"
    )
    assert len(anchors) > wave, "the input fits in one wave and proves nothing"


# --- "nobody took it" is its own answer --------------------------------------


def test_an_unpicked_group_is_told_apart_from_a_failed_one() -> None:
    """The classifier, on the exception shape Temporal actually raises.

    Deliberately NOT an end-to-end absent-worker run: the test server cannot skip
    time while an activity task is pending — it has no way to know a worker will
    never arrive — so that costs the full 60-second pickup budget in real time and
    belongs in `tests/integration/`. What is checkable here is the part that can be
    WRONG: which failures get the sentence that says re-running will not help.
    """
    unreached = ActivityError(
        "Activity task failed", scheduled_event_id=1, started_event_id=0,
        identity="", activity_type="run_review_group", activity_id="1",
        retry_state=None,
    )
    unreached.__cause__ = TemporalTimeoutError(
        "activity ScheduleToStart timeout",
        type=TimeoutType.SCHEDULE_TO_START, last_heartbeat_details=[],
    )
    assert out_of_band.is_unreached(unreached) is True

    # A pass that a worker DID take and that then ran out of time is the opposite
    # answer: something is polling, and the next run is worth making.
    ran_out = ActivityError(
        "Activity task failed", scheduled_event_id=1, started_event_id=2,
        identity="host", activity_type="run_review_group", activity_id="1",
        retry_state=None,
    )
    ran_out.__cause__ = TemporalTimeoutError(
        "activity StartToClose timeout",
        type=TimeoutType.START_TO_CLOSE, last_heartbeat_details=[],
    )
    assert out_of_band.is_unreached(ran_out) is False
    assert out_of_band.is_unreached(RuntimeError("the model refused")) is False


def test_the_unreached_sentence_says_re_running_will_not_help() -> None:
    """Because that is the whole of what separates it from every other reason.

    A worker that is not running is the named boundary of this feature: nothing
    was reviewed and nothing will be until somebody starts it. A reason that read
    like the others would send an operator into a retry loop.

    Fabricated in the shape the dispatch helper RAISES (`out_of_band.unreached_error`),
    not as the bare ActivityError above: that one is what the classifier must still
    recognise underneath, and no longer what a workflow receives.
    """
    timed_out = ActivityError(
        "Activity task failed", scheduled_event_id=1, started_event_id=0,
        identity="", activity_type="run_review_group", activity_id="1",
        retry_state=None,
    )
    timed_out.__cause__ = TemporalTimeoutError(
        "activity ScheduleToStart timeout",
        type=TimeoutType.SCHEDULE_TO_START, last_heartbeat_details=[],
    )
    failure = out_of_band.unreached_error(
        timed_out, task_queue=AGENT_JOB_QUEUE, waited=out_of_band.OUT_OF_BAND_PICKUP_BUDGET,
    )

    assert out_of_band.is_unreached(failure) is True
    reason = unreached_group_reason(failure)
    assert "host agent-job-worker is not running" in reason, reason
    assert "run_review_group" in reason, reason
    assert "nothing was reviewed" in reason, reason
    assert "ScheduleToStart" not in reason, reason


# --- the clocks derive from one object ---------------------------------------


def test_the_temporal_allowance_outlives_the_agent_s_own_cap() -> None:
    """Two literals are two caps, and they drift.

    Temporal must never kill a pass that is about to finish, so its allowance sits
    ABOVE everything the activity can legitimately spend — and it is computed from
    the same shared constant rather than restated, so raising the budget cannot
    leave this layer behind.

    The subject is the TOTAL, not the model's own cap, and that distinction became
    load-bearing with 5.M.2.g. The activity now does two things one after the other:
    it reads the group's material out of the checkout (a git call, bounded by
    `REVIEW_MATERIAL_READ_SECONDS`), and only then spends a model. The clocks are
    CONSECUTIVE, so a margin measured from the model budget alone would put Temporal
    below what a healthy pass can take — and the pass would be killed with a
    timeout, which reads exactly like a model that never answered.
    """
    assert REVIEW_GROUP_TOTAL_SECONDS > REVIEW_GROUP_BUDGET_SECONDS, (
        "the material read costs nothing, so either it is unbounded or the total "
        "stopped covering it"
    )
    assert review_groups._GROUP_TIMEOUT.total_seconds() > REVIEW_GROUP_TOTAL_SECONDS
    assert (
        review_groups._GROUP_TIMEOUT.total_seconds() - REVIEW_GROUP_TOTAL_SECONDS
        == 30
    )


def test_a_group_is_not_retried_by_temporal() -> None:
    """The activity self-corrects once inside its own budget, and the RUN is the
    durable retry: a failed group leaves its units without a stored result, so the
    next run re-selects exactly those and reuses everything else. A Temporal retry
    would buy a third model pass over a group that already refused twice."""
    assert review_groups._GROUP_RETRY.maximum_attempts == 1


# --- silence is not a clean bill ---------------------------------------------


@pytest.mark.asyncio
async def test_an_empty_answer_is_not_a_reviewed_group() -> None:
    """The collapse this whole layer exists to prevent, at its last hop.

    An empty reply parses into an empty finding list, and an empty finding list is
    the strongest claim the system makes: "reviewed, no concerns". A group whose
    pass said nothing would therefore report a clean bill over material nobody
    judged — indistinguishable, downstream, from a genuinely clean group.

    The activity refuses this too (`validate_review_reply`), which is exactly why
    the case is worth pinning here: a defence that exists only on the far side of
    a wire is a defence nothing on this side can see.
    """
    _SCRIPT["a"] = "   \n  "

    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(env, [_group("a"), _group("b")])

    assert outcomes[0].reviewed is False, (
        "an empty answer was recorded as a completed review"
    )
    assert "not a clean review" in outcomes[0].reason
    assert outcomes[1].reviewed is True, "the control group was affected too"


# --- a hoisted rule reaches every group --------------------------------------


@pytest.mark.asyncio
async def test_a_hoisted_rule_reaches_the_activity_on_every_group() -> None:
    """The far end of the payload axis, asserted where it actually lands.

    The caller sends a rule bound to every group ONCE, in `shared_rules`, because
    the group is the unit of dispatch and all the copies travel inside one
    `StartWorkflowExecution` message with a hard byte ceiling. What must not
    change is what the MODEL is judged against — so the assertion is on the job
    the host worker receives, not on the input the workflow was handed.

    The control is the second rule: `only-b` is on group b alone and must stay
    there, which is what tells a restore that puts the shared rules back from one
    that hands every group everything.
    """
    lean_a, lean_b = _group("a"), _group("b")
    lean_a.rules = []
    lean_b.rules = ["only-b"]

    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(
            env, [lean_a, lean_b], shared_rules=["shared-1", "shared-2"],
        )

    assert _rules_seen["a"] == ["shared-1", "shared-2"]
    assert _rules_seen["b"] == ["shared-1", "shared-2", "only-b"]
    assert all(o.rules_restored == 2 for o in outcomes), (
        "the echo the caller reads to detect a stale orchestrator did not travel"
    )


@pytest.mark.asyncio
async def test_a_run_that_hoisted_nothing_is_dispatched_exactly_as_it_arrived(
) -> None:
    """The other half of the skew, and the reason the echo is a COUNT.

    An older review-service sends no `shared_rules` at all. This workflow must
    then change nothing — and must say so with a zero the caller can read, rather
    than by silence, which is what "the orchestrator dropped my rules" looks
    like from the other direction.
    """
    async with await WorkflowEnvironment.start_time_skipping() as env:
        outcomes = await _run(env, [_group("a")])

    assert _rules_seen["a"] == ["a rule"]
    assert outcomes[0].rules_restored == 0
