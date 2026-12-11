"""A running review says how far it has got, in model calls (ADR-169).

At ten times big-crm's largest run a review is ~85 dispatches of reviewer calls and ~200 asks of the
second pass: hours. "Reviewing — running for 41:10" reads the same for a healthy run and a stuck
one, so `GetReviewRun` carries the calls planned and answered so far. Held here:

* the counters come from the judges that make the calls — the reviewer's waves, and the second
  pass's asks joining the plan — through the run's own progress (`run_progress`), and
  `GetReviewRun` reads them;
* two runs in flight never see each other's counters;
* outside a run, a judge reports nothing and still judges.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from ai_council_proto.ai_council.review.v1 import GetReviewRunRequest, ReviewRunState
from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
from ai_council_shared.agent_job_contract import (
    SECOND_PASS_REFUTED_KEY,
    ReviewGroupInput,
    ReviewUnitInput,
    SecondPassInput,
    wrap_review_answer,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from ai_council_shared.workflows.second_pass import SecondPassOutcome
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import Place, ReviewFinding
from review_service.group_judge import TemporalGroupJudge
from review_service.run_progress import RunProgress, context_for, current_progress
from review_service.run_registry import ReviewRunRegistry
from review_service.second_pass_judge import TemporalSecondPassJudge
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice


def _groups(count: int) -> list[ReviewGroupInput]:
    return [
        ReviewGroupInput(anchor=f"d{i}", units=[ReviewUnitInput(path=f"d{i}/a.py", operation="M")])
        for i in range(count)
    ]


def _answers(arg: ReviewGroupsInput) -> list[ReviewGroupOutcome]:
    return [
        ReviewGroupOutcome(
            anchor=g.anchor,
            reply=wrap_review_answer(json.dumps({"findings": []}), [], rules_read=0),
        )
        for g in arg.groups
    ]


class _Temporal:
    """Answers every dispatch, and records the progress it saw when each one started."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, int] | None] = []

    async def execute_workflow(self, _name: str, arg: object, **_: object) -> object:
        assert isinstance(arg, ReviewGroupsInput)
        progress = current_progress()
        self.seen.append(None if progress is None else (progress.calls_done, progress.calls_total))
        await asyncio.sleep(0)
        return _answers(arg)


def _judge(temporal: _Temporal) -> TemporalGroupJudge:
    judge = TemporalGroupJudge(host="h", namespace="n", task_queue="q")
    judge._client = temporal  # type: ignore[assignment]  # noqa: SLF001 - the seam
    return judge


@pytest.mark.asyncio
async def test_the_judge_counts_its_waves_as_they_come_back() -> None:
    temporal = _Temporal()
    progress = RunProgress()
    calls = 2 * REVIEW_CALLS_IN_FLIGHT + 3

    await asyncio.create_task(
        _judge(temporal)(_groups(calls), address=ReviewMaterialAddress(), rules_project_id="p"),
        context=context_for(progress),
    )

    assert temporal.seen == [
        (0, calls), (REVIEW_CALLS_IN_FLIGHT, calls), (2 * REVIEW_CALLS_IN_FLIGHT, calls),
    ]
    assert (progress.calls_done, progress.calls_total) == (calls, calls)


class _SecondPassClient:
    """Answers every ask of the second pass with nothing refuted, counting the asks."""

    def __init__(self) -> None:
        self.asks = 0

    async def execute_workflow(self, _name: str, arg: object, **_: object) -> object:
        assert isinstance(arg, SecondPassInput)
        self.asks += 1
        await asyncio.sleep(0)
        return SecondPassOutcome(reply=json.dumps({SECOND_PASS_REFUTED_KEY: []}))


@pytest.mark.asyncio
async def test_the_second_pass_asks_join_the_plan_and_the_count() -> None:
    """The run's calls go on past the reviewer's: the pass plans its asks the moment it knows
    its parts, and counts each as it comes back — so a run in its second pass does not read
    as finished at "199 of 199"."""
    paths = [f"src/pkg{i // 20}/m{i}.py" for i in range(400)]
    hunks = [
        Hunk(file_path=p, new_start=1,
             lines=tuple(f"+    step_{i}_{n}()  # шаг" for n in range(60)))
        for i, p in enumerate(paths)
    ]
    findings = tuple(
        ReviewFinding(rule="layering", judgement=f"finding {i}",
                      places=(Place(file_path=p, line=2),))
        for i, p in enumerate(paths)
    )
    client = _SecondPassClient()
    judge = TemporalSecondPassJudge(host="h", namespace="n", task_queue="q")
    judge._client = client  # type: ignore[assignment]  # noqa: SLF001 - the seam
    progress = RunProgress()
    progress.planned(5)
    progress.answered(5)

    await asyncio.create_task(judge(findings, hunks), context=context_for(progress))

    assert client.asks > 1, "one ask cannot show the parts joining the plan"
    assert (progress.calls_done, progress.calls_total) == (5 + client.asks, 5 + client.asks)


@pytest.mark.asyncio
async def test_outside_a_run_the_judge_reports_nothing_and_still_judges() -> None:
    temporal = _Temporal()

    judgements = await _judge(temporal)(
        _groups(3), address=ReviewMaterialAddress(), rules_project_id="p",
    )

    assert temporal.seen == [None]
    assert [j.reason for j in judgements] == ["", "", ""]


@pytest.mark.asyncio
async def test_two_runs_in_flight_keep_their_own_counters() -> None:
    registry: ReviewRunRegistry[str] = ReviewRunRegistry()
    gate = asyncio.Event()

    async def run(calls: int) -> str:
        progress = current_progress()
        assert progress is not None
        progress.planned(calls)
        progress.answered(calls - 1)
        await gate.wait()
        return "done"

    first = registry.dispatch(run_id="a", project_id="p", work=lambda: run(5))
    second = registry.dispatch(run_id="b", project_id="p", work=lambda: run(9))
    await asyncio.sleep(0)

    assert (first.progress.calls_done, first.progress.calls_total) == (4, 5)
    assert (second.progress.calls_done, second.progress.calls_total) == (8, 9)
    gate.set()
    await registry.wait("a")
    await registry.wait("b")


@pytest.mark.asyncio
async def test_the_poll_reads_the_runs_counters() -> None:
    registry: ReviewRunRegistry = ReviewRunRegistry()
    gate = asyncio.Event()

    async def run() -> None:
        progress = current_progress()
        assert progress is not None
        progress.planned(12)
        progress.answered(7)
        await gate.wait()

    registry.dispatch(run_id="r1", project_id="p", work=run)
    await asyncio.sleep(0)
    servicer = ReviewServicer(
        reader=None,  # type: ignore[arg-type]
        make_runner=lambda **_: None,  # type: ignore[arg-type,return-value]
        project_settings=NoChoice(),
        runs=registry,
    )

    answer = await servicer.get_review_run(GetReviewRunRequest(project_id="p", run_id="r1"))

    assert answer.state == ReviewRunState.RUNNING
    assert (answer.calls_done, answer.calls_total) == (7, 12)
    gate.set()
    await registry.wait("r1")
