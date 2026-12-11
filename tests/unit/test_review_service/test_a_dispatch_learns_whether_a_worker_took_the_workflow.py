"""A dispatch must learn whether a WORKER took the workflow, not only that the
server accepted the start.

## The defect this closes, measured live

2026-09-09, the first real click of the review button on the stand. The
orchestrator image did not carry `ReviewChangeWorkflow`, so a worker picked the
first workflow task up, refused it by name, and Temporal rescheduled it — by
default forever. `execute_workflow` blocks on the RESULT, so review-service sat
for the whole measurement ceiling (1383 s = 23 minutes) over a refusal the
worker had already spelled out, and the screen said "Reviewing…" the entire
time. Nothing failed, nothing was lost, and the run was genuinely still running.

The worker's reply was in Temporal's own history within half a second:

    t= 0.00  state=1 attempt=1 hist=2      (dispatched, nobody has looked yet)
    t= 0.51  state=2 attempt=2 hist=4      (a worker looked, and refused)
    t=10.07  state=2 attempt=3 hist=4      (Temporal's second attempt)

    event 4  WorkflowTaskFailed  cause=14
      'Workflow class ProbeWorkflowNoWorkerHasThisName is not registered on this
       worker, available workflows: AnalysisJobReconciliationSweepWorkflow, …'

Probe, re-runnable against any stand (it starts a name no worker registers and
terminates it afterwards):

    h = await client.start_workflow("NoWorkerHasThisName", "x",
                                    id=f"probe-{time.time()}",
                                    task_queue="ai-council-orchestrator")
    (await h.describe()).raw_description.pending_workflow_task.attempt   # -> 2
    [e async for e in h.fetch_history_events()][3]                       # -> the refusal

So the answer to "did anyone pick this up?" is available in ~1 s, and the answer
to "has it finished?" takes up to 23 minutes. They are two questions about two
different events, and no `n` turns one budget into the other.

## What is asserted, and what is deliberately NOT

Only the doer's own reply mints a verdict here. A bumped attempt with no
`WorkflowTaskFailed` event means a worker STARTED the task and never answered (a
workflow-task timeout) — that is "we could not tell", not a refusal, and this
file pins that it produces no verdict at all rather than a plausible one.

The fakes stand in for `temporalio`, so every field they carry is taken from
temporalio's OWN schema — the real `DescribeWorkflowExecutionResponse` and the
real `HistoryEvent` — and the two names this module reads off the SDK's dataclass
are asserted against the SDK below. A hand-built stand-in would otherwise vouch
for a field the library does not have.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time

import pytest
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_change import ReviewChangeMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service import change_measurer as measurer_module
from review_service.change_measurer import (
    MeasurementOutcome,
    TemporalChangeMeasurer,
)
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.api.workflowservice.v1 import DescribeWorkflowExecutionResponse
from temporalio.client import WorkflowExecutionDescription

_ADDRESS = ReviewMaterialAddress(
    project_id="p-1", repo_id="r-1",
    base_sha="a" * 40, head_sha="b" * 40,
)

_FILES = [ChangedFile(operation="M", path="a.py")]

#: The worker's own words, copied from the live history above.
_NOT_REGISTERED = (
    "Workflow class ReviewChangeWorkflow is not registered on this worker, "
    "available workflows: AnalyzeProjectWorkflow, ReviewGroupsWorkflow, "
    "SecondPassWorkflow"
)


def _refusal_event(message: str) -> HistoryEvent:
    """The event Temporal writes when a worker refuses a workflow task."""
    event = HistoryEvent()
    event.event_type = EventType.EVENT_TYPE_WORKFLOW_TASK_FAILED
    event.workflow_task_failed_event_attributes.failure.message = message
    return event


def _started_event() -> HistoryEvent:
    event = HistoryEvent()
    event.event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED
    return event


class _Handle:
    """A workflow handle whose three reads are scripted independently.

    Independently on purpose: the defect lives in the gap between "the result is
    not here yet" and "a worker already said no", so a fake that derived one from
    the other could not express it.
    """

    def __init__(
        self, *, answer: object, attempt: int, history: list[HistoryEvent],
        describe_error: Exception | None = None, answer_after: float = 0.0,
    ) -> None:
        self._answer = answer
        self._attempt = attempt
        self._history = history
        self._describe_error = describe_error
        self._answer_after = answer_after
        self.describes = 0

    async def result(self) -> object:
        if self._answer is _HANG:
            await asyncio.Event().wait()
        # `answer_after` exists because of a MEASURED vacuity, 2026-09-09: with an
        # instant answer the dispatch's race is decided before the watch has said
        # anything, so two mutations that made the watch mint a verdict out of
        # SILENCE survived every assertion in this file. A test about what the
        # watch does has to be an input where the watch is what decides.
        if self._answer_after:
            await asyncio.sleep(self._answer_after)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer

    async def describe(self) -> _Description:
        self.describes += 1
        if self._describe_error is not None:
            raise self._describe_error
        raw = DescribeWorkflowExecutionResponse()
        raw.pending_workflow_task.attempt = self._attempt
        return _Description(raw)

    def fetch_history_events(self) -> object:
        return _Events(self._history)


@dataclasses.dataclass
class _Description:
    raw_description: DescribeWorkflowExecutionResponse


class _Events:
    def __init__(self, events: list[HistoryEvent]) -> None:
        self._events = events

    def __aiter__(self) -> _Events:
        self._left = list(self._events)
        return self

    async def __anext__(self) -> HistoryEvent:
        if not self._left:
            raise StopAsyncIteration
        return self._left.pop(0)


class _Client:
    def __init__(self, handle: _Handle) -> None:
        self._handle = handle
        self.calls: list[dict[str, object]] = []

    async def start_workflow(
        self, name: str, arg: object, **kwargs: object,
    ) -> _Handle:
        self.calls.append({"name": name, "arg": arg, **kwargs})
        return self._handle


_HANG = object()


def _measurer(client: _Client) -> TemporalChangeMeasurer:
    made = TemporalChangeMeasurer(
        host="temporal:7233", namespace="ai-council",
        task_queue="ai-council-orchestrator",
    )
    made._client = client  # type: ignore[assignment]  # noqa: SLF001 - the seam under test
    return made


# --- the instrument is the SDK's, not this file's ----------------------------


def test_the_two_names_this_module_reads_belong_to_the_sdk() -> None:
    """Derived, not restated: a fake cannot vouch for a field temporalio lacks.

    Both are what the acceptance watch actually reads — the description's raw
    proto, and the history event's refusal attributes. If either is renamed by an
    SDK bump, this fails here rather than making every test below pass over a
    watch that can no longer see anything.
    """
    described = {f.name for f in dataclasses.fields(WorkflowExecutionDescription)}
    assert "raw_description" in described

    assert "pending_workflow_task" in {
        f.name for f in DescribeWorkflowExecutionResponse.DESCRIPTOR.fields
    }
    assert "attempt" in {
        f.name
        for f in DescribeWorkflowExecutionResponse.DESCRIPTOR.fields_by_name[
            "pending_workflow_task"
        ].message_type.fields
    }
    assert "workflow_task_failed_event_attributes" in {
        f.name for f in HistoryEvent.DESCRIPTOR.fields
    }


# --- a refusal is the worker's own reply, and it travels ---------------------


@pytest.mark.asyncio
async def test_a_workers_refusal_becomes_the_reason_verbatim() -> None:
    """The words come from the worker, not from this service's guess at them.

    The list of workflows the image DOES carry is the diagnostic half — it is
    what lets a reader see `ReviewGroupsWorkflow` present and this one absent,
    and conclude the running image is older than the code. So it is carried
    whole rather than summarised into "not registered".
    """
    client = _Client(_Handle(
        answer=_HANG, attempt=2, history=[_started_event(), _refusal_event(_NOT_REGISTERED)],
    ))

    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=10)

    assert _NOT_REGISTERED in out.measurement.reason
    assert out.measurement.files == []
    # UNDETERMINED, and that is the half a `cause` measurement settled:
    # `WORKFLOW_WORKER_UNHANDLED_FAILURE` (14) covers BOTH "this worker does not
    # carry the class" and "the workflow body raised", so a workflow-task
    # failure cannot be read as a verdict on the work. The live proof: the
    # execution this refusal came from COMPLETED after a redeploy.
    assert out.outcome is MeasurementOutcome.UNDETERMINED


@pytest.mark.asyncio
async def test_the_refusal_does_not_wait_for_the_measurement_ceiling() -> None:
    """The whole point, and the input where the old implementation hangs.

    The budget is left at its real 1383 s. An implementation that learns about
    the refusal only by awaiting the result answers in 23 minutes — which this
    bound turns into a failure rather than a wait nobody watches.
    """
    client = _Client(_Handle(
        answer=_HANG, attempt=2, history=[_refusal_event(_NOT_REGISTERED)],
    ))

    started = time.monotonic()
    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=10)

    assert time.monotonic() - started < 5
    # The WORKER's words, not merely "some reason": measured on the first red
    # run of this file, `assert out.measurement.reason` was satisfied by an unrelated
    # AttributeError from the fake, so the timing half would have passed over an
    # implementation with no acceptance watch in it at all.
    assert _NOT_REGISTERED in out.measurement.reason
    assert measurer_module.review_measure_budget_seconds() > 1000


@pytest.mark.asyncio
async def test_the_refusal_says_the_workflow_was_not_cancelled() -> None:
    """A reader who concludes the run is dead would start a second one.

    Temporal keeps retrying the workflow task, so the dispatch is still there and
    will run the moment the cause is fixed. What this attempt lost is its own
    read of the answer, and the wording has to separate those two.
    """
    client = _Client(_Handle(
        answer=_HANG, attempt=2, history=[_refusal_event(_NOT_REGISTERED)],
    ))

    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=10)

    assert "not cancelled" in out.measurement.reason
    assert "Next step" in out.measurement.reason


@pytest.mark.asyncio
async def test_the_hunk_road_learns_it_too() -> None:
    """Both roads go through one dispatch, so neither can be taught separately."""
    client = _Client(_Handle(
        answer=_HANG, attempt=2, history=[_refusal_event(_NOT_REGISTERED)],
    ))

    out = await asyncio.wait_for(
        _measurer(client).hunks(_ADDRESS, _FILES), timeout=10,
    )

    assert _NOT_REGISTERED in out.measurement.reason
    assert out.measurement.hunks == []


# --- what may NOT mint a verdict ---------------------------------------------


@pytest.mark.asyncio
async def test_a_healthy_dispatch_is_not_delayed_by_the_watch() -> None:
    """The control for every assertion above: a run nobody refused answers now.

    A watch that waited out its own ceiling before reading the result would pass
    every refusal test in this file and add fifteen seconds to every healthy
    measurement — invisible in a suite, obvious to a person.
    """
    answer = ReviewChangeMeasurement(files=list(_FILES), head_sha="b" * 40)
    client = _Client(_Handle(answer=answer, attempt=1, history=[_started_event()]))

    started = time.monotonic()
    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=10)

    assert time.monotonic() - started < 2
    assert [f.path for f in out.measurement.files] == ["a.py"]
    assert out.measurement.reason == ""


@pytest.mark.asyncio
async def test_a_started_task_that_never_answered_mints_no_verdict() -> None:
    """A workflow-task TIMEOUT bumps the attempt and leaves no reply behind.

    "A worker started it and went away" is not "a worker refused it": the first
    is silence, and silence is not the doer's reply. Naming it as a refusal would
    put a cause in the record that nobody stated. It stays the long ceiling's
    business — the gap a fifth run state would express.
    """
    answer = ReviewChangeMeasurement(files=list(_FILES))
    client = _Client(_Handle(
        answer=answer, attempt=3, history=[_started_event()], answer_after=1.5,
    ))

    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=10)

    assert out.measurement.reason == ""
    assert [f.path for f in out.measurement.files] == ["a.py"]


@pytest.mark.asyncio
async def test_a_watch_that_cannot_see_never_becomes_the_runs_verdict() -> None:
    """Temporal refusing to describe says nothing about the measurement.

    The watch is an extra read alongside the answer, so its own failure must cost
    nothing: the answer still arrives, and no reason is invented from the fact
    that a second read did not work.
    """
    answer = ReviewChangeMeasurement(files=list(_FILES))
    client = _Client(_Handle(
        answer=answer, attempt=2, history=[_refusal_event(_NOT_REGISTERED)],
        describe_error=RuntimeError("describe: connection refused"),
        answer_after=1.5,
    ))

    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=10)

    assert out.measurement.reason == ""
    assert [f.path for f in out.measurement.files] == ["a.py"]
