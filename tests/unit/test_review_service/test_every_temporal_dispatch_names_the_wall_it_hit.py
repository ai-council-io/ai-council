"""Every module of review-service that dispatches to Temporal names the size wall it hit (ADR-169).

Production, 2026-09-25: a review's start was refused at the gRPC frontend's 4 MiB wall and the
run said "could not reach the model" — the one road that knew any wall knew only the 2 MiB one,
and the other two roads knew none. Three walls, three roads, one question each: does the sentence
a person reads say what happened?

    start over 2 MiB   INVALID_ARGUMENT    "Blob data size exceeds limit."        never started
    start over 4 MiB   RESOURCE_EXHAUSTED  "grpc: received message after ..."     never started
    result over 2 MiB  the execution is TERMINATED, "... Result exceeds size limit."
                                                                       done, answer destroyed

The population is DERIVED: every module under ``review_service`` that calls ``execute_workflow``
or ``start_workflow``, read from the source tree. A module that starts dispatching tomorrow fails
here, by name, until it has a driver below — the driver table is a registry, gated against the
code rather than remembered.

**What this does NOT establish.** Whether a module ever reaches a wall — that is each road's
volume test at ten times the largest measured, and the senders bound their messages by
construction. This holds only that a wall, if met, is named; the refusals are the measured
sentences (`review_service.temporal_walls`), so a server that rewords one is outside it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from ai_council_shared.agent_job_contract import ReviewGroupInput, ReviewUnitInput
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.change_measurer import MeasurementOutcome, TemporalChangeMeasurer
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.review_settings import ReviewerOffer
from review_service.group_judge import TemporalGroupJudge
from review_service.host_models import TemporalModelCatalog
from review_service.second_pass_judge import TemporalSecondPassJudge
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import TerminatedError
from temporalio.service import RPCError, RPCStatusCode

from tests.scale_profile import TEMPORAL_BLOB_REFUSAL, TEMPORAL_GRPC_REFUSAL

from ._temporal_dispatch import dispatching_modules

_ADDRESS = ReviewMaterialAddress(
    project_id="p-1", repo_id="r-1", base_sha="a" * 40, head_sha="b" * 40,
)


def _start_refusal(wall: str) -> Exception:
    if wall == "2 MiB":
        return RPCError(TEMPORAL_BLOB_REFUSAL, RPCStatusCode.INVALID_ARGUMENT, b"")
    return RPCError(TEMPORAL_GRPC_REFUSAL, RPCStatusCode.RESOURCE_EXHAUSTED, b"")


def _result_refusal() -> Exception:
    """As measured 2026-09-09: the sentence is on the CAUSE, and ``str(exc)`` does not carry it."""
    return WorkflowFailureError(cause=TerminatedError(
        "BadScheduleActivityAttributes: "
        "CompleteWorkflowExecutionCommandAttributes.Result exceeds size limit.",
    ))


# --- the drivers: one per dispatching module ----------------------------------------------


class _Executing:
    """A client for a module that awaits `execute_workflow`: both legs raise from that call."""

    def __init__(self, failure: Exception) -> None:
        self._failure = failure

    async def execute_workflow(self, *_: object, **__: object) -> object:
        raise self._failure


async def _group_judge(start: Exception | None, result: Exception | None) -> str:
    judge = TemporalGroupJudge(host="h", namespace="n", task_queue="q")
    judge._client = _Executing(start or result)  # type: ignore[arg-type,assignment]  # noqa: SLF001
    group = ReviewGroupInput(
        anchor="src", units=[ReviewUnitInput(path="src/a.py", operation="modified")],
    )
    [judgement] = await judge([group], address=_ADDRESS, rules_project_id="p-1")
    return judgement.reason


async def _second_pass_judge(start: Exception | None, result: Exception | None) -> str:
    judge = TemporalSecondPassJudge(host="h", namespace="n", task_queue="q")
    judge._client = _Executing(start or result)  # type: ignore[arg-type,assignment]  # noqa: SLF001
    verdict = await judge(
        (ReviewFinding(rule="r", judgement="a call that never retries",
                       places=(Place(file_path="a.py", line=11),)),),
        [Hunk(file_path="a.py", new_start=10, lines=(" def send():", "+    call()"))],
    )
    return verdict.unreadable_reason


class _Starting:
    """A client for a module that `start_workflow`s and then reads the handle."""

    def __init__(self, start: Exception | None, result: Exception | None) -> None:
        self._start = start
        self._result = result

    async def start_workflow(self, *_: object, **__: object) -> _Handle:
        if self._start is not None:
            raise self._start
        return _Handle(self._result)


class _Handle:
    def __init__(self, failure: Exception | None) -> None:
        self._failure = failure

    async def result(self) -> object:
        assert self._failure is not None
        raise self._failure

    async def describe(self) -> object:
        # Never answers before `result` does: the result leg is what is under test here.
        await asyncio.Event().wait()
        raise AssertionError  # pragma: no cover

    def fetch_history_events(self) -> object:  # pragma: no cover - never reached
        raise AssertionError


_OUTCOMES: dict[str, MeasurementOutcome] = {}


async def _change_measurer(start: Exception | None, result: Exception | None) -> str:
    measurer = TemporalChangeMeasurer(host="h", namespace="n", task_queue="q")
    measurer._client = _Starting(start, result)  # type: ignore[arg-type,assignment]  # noqa: SLF001
    files = await measurer.files(_ADDRESS)
    hunks = await measurer.hunks(_ADDRESS, [ChangedFile(operation="M", path="a.py")])
    # Both roads go through one `_ask`, so they must agree on what the refusal proves.
    assert files.outcome == hunks.outcome
    _OUTCOMES["change_measurer"] = files.outcome
    return files.measurement.reason


_Driver = Callable[[Exception | None, Exception | None], Awaitable[str]]


async def _host_models(start: Exception | None, result: Exception | None) -> str:
    """A catalogue refresh whose ask hits a wall: the sentence its log would carry."""
    catalog = TemporalModelCatalog(
        host="h", namespace="n", task_queue="q", fallback=ReviewerOffer.built_in(),
    )
    catalog._client = _Starting(start, result)  # type: ignore[assignment]  # noqa: SLF001
    await catalog.refresh_and_apply(lambda _offer: None)
    return catalog.last_failure


#: One driver per module that dispatches to Temporal. Gated below against the source tree.
_DRIVERS: dict[str, _Driver] = {
    "review_service.group_judge": _group_judge,
    "review_service.second_pass_judge": _second_pass_judge,
    "review_service.change_measurer": _change_measurer,
    "review_service.host_models": _host_models,
}


def test_every_dispatching_module_has_a_driver() -> None:
    derived = dispatching_modules()
    assert derived, "no module dispatches to Temporal; the scan found nothing to hold"
    assert derived == set(_DRIVERS), (
        f"dispatching without a driver: {sorted(derived - set(_DRIVERS))}; "
        f"a driver for a module that no longer dispatches: {sorted(set(_DRIVERS) - derived)}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("module", sorted(_DRIVERS))
@pytest.mark.parametrize("wall", ["2 MiB", "4 MiB"])
async def test_a_refused_start_says_nothing_started_and_names_its_wall(
    module: str, wall: str,
) -> None:
    reason = await _DRIVERS[module](_start_refusal(wall), None)

    assert "never started" in reason, reason
    assert wall in reason, reason
    assert "could not reach the model" not in reason, reason


@pytest.mark.asyncio
@pytest.mark.parametrize("module", sorted(_DRIVERS))
async def test_a_refused_result_says_the_answer_could_not_be_returned(module: str) -> None:
    reason = await _DRIVERS[module](None, _result_refusal())

    assert "could not be returned" in reason, reason
    assert "could not reach the model" not in reason, reason


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [_start_refusal("4 MiB"), _result_refusal()])
async def test_a_measurement_a_wall_refused_is_refused_not_undetermined(
    failure: Exception,
) -> None:
    """A refused start never ran, and a terminated execution is over: in both, the doer's
    answer is final and asking again the same way meets the same wall — the proven negative,
    not "we lost sight of it"."""
    is_start = isinstance(failure, RPCError)
    await _change_measurer(failure if is_start else None, None if is_start else failure)

    assert _OUTCOMES["change_measurer"] is MeasurementOutcome.REFUSED
