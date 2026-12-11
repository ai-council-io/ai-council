"""A run that stopped waiting must not report that the work failed.

## The defect, measured live rather than reasoned

2026-09-09. A branch review reported::

    GET .../review-runs/01d930c2f84b5b312fa0b9080b910d14  ->  200
    {"state": "FAILED",
     "failure_reason": "the review run did not complete: reading the change
       outlived its 1383s ceiling (dispatch review-change-518c0567204d178f7ca6dcbf).
       The measurement was not cancelled and may still be working, ..."}

and the workflow that dispatch names finished successfully minutes later, once
the worker carrying it was redeployed::

    review-change-518c0567204d178f7ca6dcbf   Status COMPLETED   HistoryLength 8

**The text was right and the state contradicted it.** "May still be working" is
the honest report of an unknown; `FAILED` is a proven negative, and nobody
proved it — our own patience ran out. That is
`a-delivery-verdict-is-produced-by-the-doer-and-must-reach-the-caller` rule 4
read backwards: everything except an explicit negative FROM THE DOER is unknown.

Found by the peer session `ai-council-f1`, which polled the same run twice a day
apart; reproduced here from Temporal's own history.

## What is pinned

That the registry has somewhere to put "we could not tell", and that reaching it
requires a marker the failing code raises deliberately — an ordinary exception
still means FAILED, so a bug cannot quietly become an unknown.
"""

from __future__ import annotations

import asyncio

import pytest
from review_service.run_registry import (
    ReviewRunRegistry,
    RunState,
    RunUndeterminedError,
)


def _registry() -> ReviewRunRegistry[str]:
    return ReviewRunRegistry()


async def _dispatch(registry: ReviewRunRegistry[str], work: object) -> str:
    async def body() -> str:
        if isinstance(work, BaseException):
            raise work
        return str(work)

    record = registry.dispatch(run_id="run-1", project_id="p-1", work=body)
    await registry.wait(record.run_id)
    return record.run_id


# --- the two verdicts a stopped run can carry --------------------------------


@pytest.mark.asyncio
async def test_an_undetermined_run_is_not_reported_as_a_failure() -> None:
    """The live case above: the ceiling expired and nobody said the work failed."""
    registry = _registry()
    run_id = await _dispatch(registry, RunUndeterminedError(
        "reading the change outlived its 1383s ceiling; the measurement was not "
        "cancelled and may still be working",
    ))

    record = registry.get(run_id, project_id="p-1")

    assert record is not None
    assert record.state is RunState.UNDETERMINED
    assert record.state is not RunState.FAILED
    assert "may still be working" in record.failure_reason


@pytest.mark.asyncio
async def test_an_ordinary_failure_is_still_a_failure() -> None:
    """The control, and it is what stops the fix from swallowing real breakage.

    Without it, "map every exception to UNDETERMINED" passes the assertion above
    and turns every bug in a run into "we could not tell" — a state nobody acts
    on, which is a quieter way of losing the same information.
    """
    registry = _registry()
    run_id = await _dispatch(registry, ValueError("two files claim one path"))

    record = registry.get(run_id, project_id="p-1")

    assert record is not None
    assert record.state is RunState.FAILED
    assert "two files claim one path" in record.failure_reason


@pytest.mark.asyncio
async def test_a_completed_run_is_untouched_by_any_of_this() -> None:
    """The second control: the happy path still reaches COMPLETED with its answer."""
    registry = _registry()
    run_id = await _dispatch(registry, "the answer")

    record = registry.get(run_id, project_id="p-1")

    assert record is not None
    assert record.state is RunState.COMPLETED
    assert record.result == "the answer"
    assert record.failure_reason == ""


@pytest.mark.asyncio
async def test_a_cancelled_run_says_nothing_about_the_work_either() -> None:
    """Cancelling is OUR act, and the workflow it was waiting on keeps going.

    The registry cancels on shutdown, and the Temporal execution behind the run
    is not cancelled with it — the measurer says so in its own words. So a
    cancelled run is the same kind of answer as an expired ceiling: something we
    know about ourselves, and nothing about the work.

    THIS TEST IS THE ONLY READER. Measured by the peer session `ai-council-f1`
    and reproduced: no production caller cancels a run task, so the state written
    here is read nowhere but in this file — a poll after a shutdown necessarily
    reaches a different process and gets UNKNOWN. The branch is kept anyway,
    because FAILED would be a proven negative nobody produced, and the first
    caller that DOES cancel a run would inherit it. The limit is written at the
    branch as well, not only here.
    """
    registry = _registry()

    async def forever() -> str:
        await asyncio.Event().wait()
        return "never"

    record = registry.dispatch(run_id="run-2", project_id="p-1", work=forever)
    assert record.task is not None
    record.task.cancel()
    await registry.wait(record.run_id)

    read = registry.get(record.run_id, project_id="p-1")

    assert read is not None
    assert read.state is RunState.UNDETERMINED
    assert "cancel" in read.failure_reason.lower()


def test_the_marker_must_be_raised_deliberately() -> None:
    """`RunUndeterminedError` is not a base class anything else inherits by accident.

    It exists so a run can SAY the difference; if it sat above `Exception` in the
    hierarchy every failure would arrive as an unknown and the control above
    could not go red.
    """
    assert issubclass(RunUndeterminedError, Exception)
    assert not issubclass(ValueError, RunUndeterminedError)
    assert not issubclass(TimeoutError, RunUndeterminedError)
