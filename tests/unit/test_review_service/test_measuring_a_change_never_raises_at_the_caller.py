"""The review-service client for the two measurement workflows.

`domain.run` must be able to ask two questions — *which files changed* and
*what are the hunks for these files* — without holding an opinion about
Temporal, and without a transport failure taking the run with it. So this
adapter never raises: every failure becomes the `reason` field the caller
already knows how to read, exactly as `TemporalGroupJudge` does for a group.

The Temporal client is faked at the seam this module owns (`_get_client`), not
inside `temporalio`. What is under test is the dispatch and the failure policy;
a fake of the library would only test the library's shape as I remember it.

Every test below is an input where a plausible wrong implementation — one that
lets the client's exception out, forgets the second road's own id, or waits on
the RUN budget instead of the measurement one — answers differently.

Both roads answer with a `Reading`: the measurement, and what the ATTEMPT
established. The second half is not decoration — `reason` on the measurement is
the doer's word and always proven, while a client-side failure (our ceiling, a
lost read) is not, and collapsing the two is how a run that later COMPLETED came
to be reported as FAILED. Which outcome each failure earns is asserted below.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from ai_council_shared.agent_budgets import review_measure_budget_seconds
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.workflows.review_change import (
    ReviewChangeInput,
    ReviewChangeMeasurement,
    ReviewHunksInput,
    ReviewHunksMeasurement,
)
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service import change_measurer as measurer_module
from review_service.change_measurer import (
    CHANGE_WORKFLOW_NAME,
    HUNKS_WORKFLOW_NAME,
    MeasurementOutcome,
    TemporalChangeMeasurer,
)
from temporalio.api.workflowservice.v1 import DescribeWorkflowExecutionResponse
from temporalio.exceptions import WorkflowAlreadyStartedError

_ADDRESS = ReviewMaterialAddress(
    project_id="p-1", repo_id="r-1",
    base_sha="a" * 40, head_sha="b" * 40,
)

_FILES = [
    ChangedFile(operation="M", path="a.py"),
    ChangedFile(operation="R100", path="new.py", previous_path="old.py"),
]


class _Client:
    """Answers `start_workflow` from a script, and records how it was called.

    The dispatch starts the workflow and then reads it in two ways — the result,
    and whether a worker accepted the first workflow task — so the fake hands
    back a handle rather than the answer. What each test here scripts is the
    RESULT; the acceptance read is answered "nobody has refused it" throughout,
    which is the state every test in this file is about. The refusal state has
    its own file (`test_a_dispatch_learns_whether_a_worker_took_the_workflow`).
    """

    def __init__(self, answer: object) -> None:
        self._answer = answer
        self.calls: list[dict[str, object]] = []

    async def start_workflow(
        self, name: str, arg: object, **kwargs: object,
    ) -> _Handle:
        self.calls.append({"name": name, "arg": arg, **kwargs})
        if isinstance(self._answer, Exception):
            raise self._answer
        return _Handle(self._answer)


class _ByName(_Client):
    """Answers each workflow with the measurement ITS road produces."""

    def __init__(self, answers: dict[str, object]) -> None:
        super().__init__(None)
        self._answers = answers

    async def start_workflow(
        self, name: str, arg: object, **kwargs: object,
    ) -> _Handle:
        self.calls.append({"name": name, "arg": arg, **kwargs})
        return _Handle(self._answers[name])


class _Handle:
    """What `start_workflow` hands back: an answer, and two reads about it."""

    def __init__(self, answer: object) -> None:
        self._answer = answer

    async def result(self) -> object:
        if self._answer is _HANG:
            await asyncio.Event().wait()
        return self._answer

    async def describe(self) -> _Description:
        # attempt 1 = scheduled once and not yet retried: no worker has refused
        # it. The field is temporalio's own, on temporalio's own message.
        raw = DescribeWorkflowExecutionResponse()
        raw.pending_workflow_task.attempt = 1
        return _Description(raw)

    def fetch_history_events(self) -> _NoEvents:
        return _NoEvents()


@dataclasses.dataclass
class _Description:
    raw_description: DescribeWorkflowExecutionResponse


class _NoEvents:
    def __aiter__(self) -> _NoEvents:
        return self

    async def __anext__(self) -> object:
        raise StopAsyncIteration


_HANG = object()


def _measurer(client: _Client) -> TemporalChangeMeasurer:
    made = TemporalChangeMeasurer(
        host="temporal:7233", namespace="ai-council",
        task_queue="ai-council-orchestrator",
    )
    made._client = client  # type: ignore[assignment]  # noqa: SLF001 - the seam under test
    return made


# --- the answer travels, and the ask travels with it -------------------------


@pytest.mark.asyncio
async def test_the_file_list_comes_back_as_the_workflow_answered_it() -> None:
    client = _Client(ReviewChangeMeasurement(
        files=list(_FILES), base_sha="a" * 40, head_sha="b" * 40,
    ))

    out = await _measurer(client).files(_ADDRESS)

    assert [f.path for f in out.measurement.files] == ["a.py", "new.py"]
    assert out.measurement.head_sha == "b" * 40
    assert out.measurement.reason == ""
    assert out.outcome is MeasurementOutcome.MEASURED


@pytest.mark.asyncio
async def test_the_file_road_dispatches_its_own_workflow_by_name() -> None:
    """By NAME, with the address inside — no compile-time coupling either way."""
    client = _Client(ReviewChangeMeasurement())

    await _measurer(client).files(_ADDRESS)

    call = client.calls[0]
    assert call["name"] == CHANGE_WORKFLOW_NAME == "ReviewChangeWorkflow"
    assert call["arg"] == ReviewChangeInput(address=_ADDRESS)
    assert call["task_queue"] == "ai-council-orchestrator"
    assert call["result_type"] is ReviewChangeMeasurement


@pytest.mark.asyncio
async def test_the_hunk_road_carries_the_files_it_was_asked_about() -> None:
    """Both ends of a rename reach the workflow, or `-M` cannot match it.

    A client that shipped only `path` would take the whole file for an addition
    and every untouched line would become reviewable material.
    """
    client = _Client(ReviewHunksMeasurement(hunks=[DiffHunk(file_path="a.py", new_start=1)]))

    out = await _measurer(client).hunks(_ADDRESS, _FILES)

    call = client.calls[0]
    assert call["name"] == HUNKS_WORKFLOW_NAME == "ReviewHunksWorkflow"
    assert call["arg"] == ReviewHunksInput(address=_ADDRESS, files=_FILES)
    assert call["result_type"] is ReviewHunksMeasurement
    assert [h.file_path for h in out.measurement.hunks] == ["a.py"]


@pytest.mark.asyncio
async def test_asking_for_no_files_pays_for_no_dispatch() -> None:
    """The empty ask is answered here, not by starting a workflow to learn it.

    The sibling check inside `ReviewHunksWorkflow` guards a different cost — the
    clone the prologue would stand up — and covers callers this class does not
    front. This one saves the dispatch itself.
    """
    client = _Client(ReviewHunksMeasurement(hunks=[DiffHunk(file_path="never.py", new_start=1)]))

    out = await _measurer(client).hunks(_ADDRESS, [])

    assert client.calls == []
    assert out.measurement.hunks == []
    assert out.measurement.reason == ""
    assert out.outcome is MeasurementOutcome.MEASURED


# --- a dead transport is a reason, on both roads -----------------------------


@pytest.mark.asyncio
async def test_an_unreachable_temporal_becomes_a_reason_on_the_file_road() -> None:
    client = _Client(RuntimeError("connection refused"))

    out = await _measurer(client).files(_ADDRESS)

    assert out.measurement.files == []
    assert "connection refused" in out.measurement.reason
    # REFUSED, not undetermined: the dispatch never left this process, so no
    # execution exists and no later event can turn this into an answer.
    assert out.outcome is MeasurementOutcome.REFUSED


@pytest.mark.asyncio
async def test_an_unreachable_temporal_becomes_a_reason_on_the_hunk_road() -> None:
    client = _Client(RuntimeError("connection refused"))

    out = await _measurer(client).hunks(_ADDRESS, _FILES)

    assert out.measurement.hunks == []
    assert "connection refused" in out.measurement.reason
    assert out.outcome is MeasurementOutcome.REFUSED


@pytest.mark.asyncio
async def test_the_workflow_refusing_is_the_doers_own_negative() -> None:
    """The one input where the classifier itself is exercised, and it was MISSING.

    Measured 2026-09-09: a mutation making `_outcome_of` answer UNDETERMINED for
    a non-empty `reason` survived the whole battery, because every refusal test
    in this file raises from `start_workflow` and every servicer test scripts the
    outcome in its own fake. Nothing drove the real classifier over a measurement
    the WORKFLOW had refused — the case the field exists for.

    `reason` on the measurement is documented as the doer's word, so a non-empty
    one is a proven negative: the workflow ran, read what it could, and said no.
    Calling that "we could not tell" would send a person to wait for an answer
    that has already arrived.
    """
    client = _Client(ReviewChangeMeasurement(
        base_sha="b", head_sha="h", reason="git could not read b..h in the clone",
    ))

    out = await _measurer(client).files(_ADDRESS)

    assert out.outcome is MeasurementOutcome.REFUSED
    assert "git could not read" in out.measurement.reason


@pytest.mark.asyncio
async def test_the_hunk_workflow_refusing_is_the_doers_negative_too() -> None:
    """The same classifier, the other road — one derivation, both callers."""
    client = _Client(ReviewHunksMeasurement(reason="the clone went away"))

    out = await _measurer(client).hunks(_ADDRESS, _FILES)

    assert out.outcome is MeasurementOutcome.REFUSED
    assert "the clone went away" in out.measurement.reason


@pytest.mark.asyncio
async def test_a_measurement_already_in_flight_is_named_as_that() -> None:
    """Not "could not reach Temporal" — the system is doing what was asked.

    The id is derived from the ask, so a double click lands on the same id and
    Temporal refuses the second. Reporting that as a transport failure sends the
    reader to check a queue that is at that moment healthy.
    """
    client = _Client(WorkflowAlreadyStartedError("dup", "ReviewChangeWorkflow"))

    out = await _measurer(client).files(_ADDRESS)

    assert "already" in out.measurement.reason
    assert "could not reach" not in out.measurement.reason
    # Nothing failed at all — the work is in flight. Reporting a failure here
    # would tell a person to act on a system doing exactly what they asked.
    assert out.outcome is MeasurementOutcome.UNDETERMINED


@pytest.mark.asyncio
async def test_outliving_the_ceiling_names_the_ceiling_and_not_an_empty_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`str(TimeoutError())` is the EMPTY STRING.

    A generic branch renders "could not measure: ." — a dangling colon where the
    cause belongs, for the one exception this call is most likely to raise.

    The budget is patched by NAME: an implementation that waited on
    `review_run_budget_seconds` instead would keep the real 1560s ceiling here
    and never answer, which the outer wait turns into a failure rather than a
    hang.
    """
    monkeypatch.setattr(
        measurer_module, "review_measure_budget_seconds", lambda: 0.05,
    )
    client = _Client(_HANG)

    out = await asyncio.wait_for(_measurer(client).files(_ADDRESS), timeout=5)

    assert ": ." not in out.measurement.reason
    assert "0" in out.measurement.reason  # the ceiling it actually waited on
    assert out.measurement.files == []
    # The whole point of the outcome: the reason already says "may still be
    # working", and a REFUSED beside those words would be the state
    # contradicting the text — measured live on 2026-09-09.
    assert out.outcome is MeasurementOutcome.UNDETERMINED


def test_the_measurement_ceiling_is_the_one_this_module_waits_on() -> None:
    """Read from the module, not restated: the two budgets differ by ~180s."""
    assert measurer_module.review_measure_budget_seconds is (
        review_measure_budget_seconds
    )


# --- one id per ask, and the two roads never collide -------------------------


@pytest.mark.asyncio
async def test_the_same_ask_twice_carries_the_same_id() -> None:
    """Content, not a clock: a genuine retry must land on the id it used."""
    client = _Client(ReviewChangeMeasurement())
    made = _measurer(client)

    await made.files(_ADDRESS)
    await made.files(_ADDRESS)

    assert client.calls[0]["id"] == client.calls[1]["id"]


@pytest.mark.asyncio
async def test_two_addresses_are_two_asks() -> None:
    client = _Client(ReviewChangeMeasurement())
    made = _measurer(client)

    await made.files(_ADDRESS)
    await made.files(ReviewMaterialAddress(
        project_id="p-1", repo_id="r-1", base_sha="a" * 40, head_sha="c" * 40,
    ))

    assert client.calls[0]["id"] != client.calls[1]["id"]


@pytest.mark.asyncio
async def test_the_two_roads_at_one_address_are_two_asks() -> None:
    """They ask different questions and must not be refused as each other.

    Each road answered with ITS OWN type: the hunks road reads its answer since ADR-169
    (``unread_from``), so a double answering it with the change road's measurement would be a
    fixture no producer emits."""
    client = _ByName({
        CHANGE_WORKFLOW_NAME: ReviewChangeMeasurement(),
        HUNKS_WORKFLOW_NAME: ReviewHunksMeasurement(),
    })
    made = _measurer(client)

    await made.files(_ADDRESS)
    await made.hunks(_ADDRESS, _FILES)

    assert client.calls[0]["id"] != client.calls[1]["id"]


@pytest.mark.asyncio
async def test_asking_about_different_files_is_a_different_ask() -> None:
    """Same ends, different question — a shared id would refuse the second."""
    client = _Client(ReviewHunksMeasurement())
    made = _measurer(client)

    await made.hunks(_ADDRESS, _FILES)
    await made.hunks(_ADDRESS, [ChangedFile(operation="M", path="a.py")])

    assert client.calls[0]["id"] != client.calls[1]["id"]


@pytest.mark.asyncio
async def test_the_order_of_the_files_is_not_part_of_the_question() -> None:
    """A dict upstream can reorder without changing what is asked.

    An order-sensitive id would turn that into a second full measurement — a
    clone stood up and a tree read again, for an answer already in hand.
    """
    client = _Client(ReviewHunksMeasurement())
    made = _measurer(client)

    await made.hunks(_ADDRESS, _FILES)
    await made.hunks(_ADDRESS, list(reversed(_FILES)))

    assert client.calls[0]["id"] == client.calls[1]["id"]
