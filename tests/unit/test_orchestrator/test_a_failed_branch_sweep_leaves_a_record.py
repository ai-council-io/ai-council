"""A branch sync pass that dies must still leave its row on Admin → Branch Sweeps.

Measured 2026-09-16 on the development stand, over the seven days its Prometheus holds:

    sum by (activityType) (increase(activity_timeout{workflowType="SyncBranchesWorkflow",
                                                    timeout_type="StartToClose"}[7d]))
      sync_project_branches  166
      refresh_branch_refs      9

Each of those failed the workflow BEFORE ``_journal``, so Admin → Branch Sweeps went on showing
the last pass that finished, and nothing on it said a pass had died. Two steps ran out of two
different allowances, so a timeout is reported with the allowance of the step that failed: the
sweep's thirty minutes printed for a ten-minute refresh would send the reader to a step that
never started.

The timeouts below are REAL — the test server's own StartToClose timeout over an allowance cut to
seconds — because the shape Temporal delivers is exactly what the sentence is built from. An
activity that raises ``TimeoutError`` itself is no substitute: the server refuses that failure
("Failure must have ApplicationFailureInfo"), measured 2026-09-16 while writing this file.

What this file does NOT establish: that histories recorded before the change still replay
(``test_workflow_replay.py``, with fixtures generated from the code before it), or that the row
reaches the page (the page's own tests hold that).
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from orchestrator_service.activities.sync_branches import (
    SWEEP_TIMEOUT,
    BranchSyncResult,
    ReposToSync,
    RepoToSync,
    StaleOverlaySpec,
)
from orchestrator_service.failure_messages import human_reason
from orchestrator_service.workflows import sync_branches as workflow_module
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ActivityError, ApplicationError, TimeoutType
from temporalio.exceptions import TimeoutError as TemporalTimeoutError

from tests.unit.test_orchestrator import test_sync_branches_workflow as sweep
from tests.unit.test_orchestrator.test_sync_branches_workflow import (  # noqa: F401 — autouse
    _reset,
)


def _a_project_with_one_repository() -> None:
    sweep._resolved.append(
        ReposToSync(
            repos=[RepoToSync(name="api", repo_id=sweep.REPO_A)],
            owner_user_id="owner-1",
        ),
    )


@pytest.mark.asyncio
async def test_a_sweep_that_fails_still_journals_why() -> None:
    _a_project_with_one_repository()
    sweep._sweep_raises.append(
        ApplicationError("git gave up half way through the sweep", non_retryable=True),
    )

    # The pass is still a FAILED run: the row is written beside the failure, it does not replace
    # it — `WorkflowKeepsFailing` counts exactly these.
    with pytest.raises(WorkflowFailureError) as failed:
        await sweep._run()

    assert len(sweep._journalled) == 1, (
        "a pass that died left no row, so the screen kept showing the last one that finished"
    )
    row = sweep._journalled[0]
    (error,) = row.errors
    # A failure of its own keeps its own words: they are already the sentence worth reading,
    # and an allowance sentence would bury them.
    assert "git gave up half way through the sweep" in error, error
    assert "within" not in error, error
    assert (row.repos_synced, row.branches_upserted) == (0, 0)
    assert row.started_at and row.finished_at
    # Whoever awaits the workflow — the button's RPC — reads the same sentence as the row.
    assert human_reason(failed.value) == error


@pytest.mark.asyncio
async def test_a_sweep_that_ran_out_of_time_says_so_with_its_own_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The measured case: Temporal's own words were all the record could have carried."""
    monkeypatch.setattr(workflow_module, "_SWEEP_TIMEOUT", timedelta(seconds=2))
    _a_project_with_one_repository()
    sweep._sweep_delay_s.append(10.0)

    with pytest.raises(WorkflowFailureError) as failed:
        await sweep._run(sandboxed=False)

    (error,) = sweep._journalled[0].errors
    assert "the branch sweep did not finish within 2 seconds" in error, error
    assert "StartToClose" not in error, error
    assert human_reason(failed.value) == error, (
        "the workflow's failure says something else than its row: the button reads the first"
    )


@pytest.mark.asyncio
async def test_a_sweep_that_went_silent_names_the_step_it_was_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production case of 2026-09-25 (ADR-168), with a REAL heartbeat timeout.

    72 of 76 passes of big-crm died as "activity Heartbeat timeout", and the only record of
    WHERE was the last heartbeat's details, which nothing read. The window is cut to a second and
    the thirty-minute allowance is left far away, so the silence is what stops the step.
    """
    monkeypatch.setattr(workflow_module, "_SWEEP_HEARTBEAT", timedelta(seconds=1))
    monkeypatch.setattr(workflow_module, "_SWEEP_TIMEOUT", timedelta(seconds=60))
    _a_project_with_one_repository()
    sweep._sweep_beats.append("content merges: 1 of 239 targets (acme-develop)")
    sweep._sweep_delay_s.append(10.0)

    with pytest.raises(WorkflowFailureError) as failed:
        await sweep._run(sandboxed=False)

    (error,) = sweep._journalled[0].errors
    assert error.startswith(
        'the branch sweep went silent for 1 second while on '
        '"content merges: 1 of 239 targets (acme-develop)" and was stopped',
    ), error
    assert "Heartbeat" not in error, error
    assert human_reason(failed.value) == error


@pytest.mark.asyncio
async def test_a_refresh_that_ran_out_of_time_names_the_refresh_and_its_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WHICH allowance is printed: the refresh's own, never the sweep's beside it."""
    monkeypatch.setattr(workflow_module, "_REFRESH_TIMEOUT", timedelta(seconds=1))
    monkeypatch.setattr(workflow_module, "_SWEEP_TIMEOUT", timedelta(seconds=2))
    _a_project_with_one_repository()
    sweep._refresh_delay_s.append(10.0)

    with pytest.raises(WorkflowFailureError):
        await sweep._run(sandboxed=False)

    assert sweep._sweep_calls == [], "the sweep ran although its refresh had failed"
    (error,) = sweep._journalled[0].errors
    assert "fetching the repositories' branch refs did not finish within 1 second " in error, error


def test_an_allowance_in_whole_minutes_is_said_in_minutes() -> None:
    """The production allowance in the unit a person reads it in — `30 minutes`, not `1800 seconds`.

    The failure is built by hand, and that is not a belief about Temporal: the two real timeouts
    above receive this shape and are asserted on the sentence it produces.
    """
    failure = ActivityError(
        "Activity task failed", scheduled_event_id=5, started_event_id=6,
        identity="orchestrator", activity_type="sync_project_branches",
        activity_id="3", retry_state=None,
    )
    failure.__cause__ = TemporalTimeoutError(
        "activity StartToClose timeout",
        type=TimeoutType.START_TO_CLOSE,
        last_heartbeat_details=[],
    )

    reason = workflow_module.failed_pass_reason("the branch sweep", SWEEP_TIMEOUT, failure)

    minutes = int(SWEEP_TIMEOUT.total_seconds() // 60)
    assert f"the branch sweep did not finish within {minutes} minutes" in reason, reason


def test_a_step_that_never_beat_is_not_given_a_place_it_never_named() -> None:
    """A silence before the first beat has no "on" to report, and inventing one would send the
    reader to a step that never started."""
    failure = ActivityError(
        "Activity task failed", scheduled_event_id=5, started_event_id=6,
        identity="orchestrator", activity_type="sync_project_branches",
        activity_id="3", retry_state=None,
    )
    failure.__cause__ = TemporalTimeoutError(
        "activity Heartbeat timeout",
        type=TimeoutType.HEARTBEAT,
        last_heartbeat_details=[],
    )

    reason = workflow_module.failed_pass_reason(
        "the branch sweep", SWEEP_TIMEOUT, failure, heartbeat=timedelta(minutes=10),
    )

    assert reason.startswith(
        "the branch sweep went silent for 10 minutes before it said what it was on",
    ), reason


@pytest.mark.asyncio
async def test_a_pass_that_could_not_resolve_its_repositories_leaves_a_row() -> None:
    sweep._resolve_raises.append(
        ApplicationError("the project row could not be read", non_retryable=True),
    )

    with pytest.raises(WorkflowFailureError):
        await sweep._run()

    assert sweep._refresh_calls == [], "a pass with no repositories went on to refresh"
    (error,) = sweep._journalled[0].errors
    assert "the project row could not be read" in error, error


@pytest.mark.asyncio
async def test_a_plan_that_failed_is_recorded_and_the_pass_still_completes() -> None:
    """`_recompute_overlays` promises its failures are recorded, never raised.

    A rebuild that missed a pass is still marked stale and the next sweep orders it again, so
    failing the whole pass over it turns a deferred rebuild into a red screen. The planning call
    was the one step that broke that promise — after the sweep had already written the graph,
    and before the row that would have said so.
    """
    _a_project_with_one_repository()
    sweep._sweep_result.append(
        BranchSyncResult(
            repos_synced=1,
            branches_upserted=7,
            edges_written=2,
            stale_overlays=[
                StaleOverlaySpec(repo_id=sweep.REPO_A, branch="feat/x", reason="tip_moved"),
            ],
        ),
    )
    sweep._plan_raises.append(ApplicationError("git diff exited 128", non_retryable=True))

    result = await sweep._run()

    assert sweep._overlay_jobs == []
    row = sweep._journalled[0]
    # The sweep's own numbers survive: it DID write the graph.
    assert (row.repos_synced, row.branches_upserted) == (1, 7)
    # Ordered one, finished none (AF-256) — the gap is what says the rebuild did not happen.
    assert (row.overlays_ordered, row.overlays_rebuilt) == (1, 0)
    (error,) = row.errors
    assert "git diff exited 128" in error, error
    assert result.errors == row.errors
