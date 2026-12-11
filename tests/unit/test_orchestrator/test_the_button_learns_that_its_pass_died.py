"""The branch button learns that the pass it started died — on a real Temporal test server.

## What production showed (2026-09-25, ADR-168)

A review of a new branch waits for the branch pass the Review page starts. The pass died every
hour, and the page said "still running" for twenty minutes, then gave up saying nothing true. Two
defects on the way from the workflow to the screen:

* a pass that died DURING the RPC's wait left the RPC as an unhandled ``WorkflowFailureError``;
* the page's poll asked "start or join" again, and a closed run is not joined — a NEW pass was
  started, so the page followed a run that did not exist when it first asked, and never learned
  the first one had failed.

Only the activities are doubled here (the workflow test's own fakes); the workflow, the
servicer and the client are the real ones, because the defect lived in what Temporal hands a
caller of ``result()`` — exactly what a mock of the client would have to be told.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator

import pytest
from ai_council_proto.ai_council.orchestrator.v1 import SyncProjectBranchesRequest
from orchestrator_service.activities.sync_branches import ReposToSync, RepoToSync
from orchestrator_service.config import settings
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.sync_branches import SyncBranchesWorkflow
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.unit.test_orchestrator import test_sync_branches_workflow as sweep
from tests.unit.test_orchestrator.test_sync_branches_workflow import (  # noqa: F401 — autouse
    _reset,
)

pytestmark = pytest.mark.asyncio


@contextlib.asynccontextmanager
async def _orchestrator() -> AsyncIterator[tuple[OrchestratorServiceImpl, Client]]:
    """The real servicer over a real client, with a worker serving the orchestrator's queue."""
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=settings.task_queue,
            workflows=[SyncBranchesWorkflow],
            activities=[
                sweep.fake_resolve, sweep.fake_sweep, sweep.fake_refresh,
                sweep.fake_refresh_v2, sweep.fake_plan, sweep.fake_plan_v2,
                sweep.fake_export, sweep.fake_version_edges, sweep.fake_cleanup,
                sweep.fake_record_run,
            ],
        )
        async with worker:
            yield OrchestratorServiceImpl(temporal_client=env.client), env.client


def _a_pass_that_dies_after_the_first_answer() -> None:
    sweep._resolved.append(
        ReposToSync(repos=[RepoToSync(name="api", repo_id=sweep.REPO_A)], owner_user_id="o"),
    )
    sweep._sweep_delay_s.append(2.0)
    sweep._sweep_raises.append(
        ApplicationError("git gave up half way through the sweep", non_retryable=True),
    )


async def test_asking_about_the_run_reports_its_death_and_starts_nothing() -> None:
    _a_pass_that_dies_after_the_first_answer()

    async with _orchestrator() as (servicer, _client):
        first = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=sweep.PID, timeout_seconds=1),
        )
        assert first.still_running, "control: the pass outlived the first answer's wait"
        assert first.run_id, "the first answer named no run to follow"

        second = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(
                project_id=sweep.PID, timeout_seconds=30, follow_run_id=first.run_id,
            ),
        )

    assert second.failed is True, second
    assert second.still_running is False
    assert second.run_id == first.run_id
    assert "git gave up half way through the sweep" in second.failure, second.failure
    (row,) = sweep._journalled
    assert [second.failure] == row.errors, "the button and the journal row tell it differently"
    assert len(sweep._sweep_calls) == 1, "following the run started another pass"


async def test_the_control_asking_without_the_run_starts_another_pass() -> None:
    """The defect itself, kept as the control: without the run id, "start or join" after the
    death starts a second pass, and nothing in its answer mentions the first."""
    _a_pass_that_dies_after_the_first_answer()

    async with _orchestrator() as (servicer, client):
        first = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=sweep.PID, timeout_seconds=1),
        )
        # Asked after the death, not during the pass: a running pass IS joined, by design.
        with pytest.raises(WorkflowFailureError):
            await client.get_workflow_handle(
                f"branch-sync-{sweep.PID}", run_id=first.run_id,
            ).result()
        second = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=sweep.PID, timeout_seconds=30),
        )

    assert first.still_running
    assert second.run_id != first.run_id, "control: asking without the run joined nothing"
    assert len(sweep._sweep_calls) == 2


async def test_following_a_run_that_finished_answers_with_what_it_did() -> None:
    """The followed run is often OVER by the time it is asked about — a pass rebuilding nothing
    takes a minute or two, and the page asks once a minute. Found live on the stand 2026-09-25:
    the handle got by id carried no result type, so the answer decoded as a plain dict and the
    servicer raised on it — a 500 on every follow, and after five of them the gateway's breaker
    closed EVERY orchestrator call for thirty seconds. The failed-run case above could not see
    it: a failure never decodes a result."""
    sweep._resolved.append(
        ReposToSync(repos=[RepoToSync(name="api", repo_id=sweep.REPO_A)], owner_user_id="o"),
    )
    sweep._sweep_delay_s.append(2.0)

    async with _orchestrator() as (servicer, client):
        first = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=sweep.PID, timeout_seconds=1),
        )
        assert first.still_running and first.run_id, "control: the pass outlived the first wait"
        # Let it finish BEFORE the follow — the shape the live defect needed.
        await client.get_workflow_handle(
            f"branch-sync-{sweep.PID}", run_id=first.run_id,
        ).result()

        second = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(
                project_id=sweep.PID, timeout_seconds=30, follow_run_id=first.run_id,
            ),
        )

    assert second.failed is False, second.failure
    assert second.still_running is False
    assert second.run_id == first.run_id
    # The fake sweep's own counters, read back through the real decoder.
    assert (second.repos_synced, second.branches_upserted, second.edges_written) == (1, 7, 2)
    assert len(sweep._sweep_calls) == 1, "following the run started another pass"
