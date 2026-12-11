"""``BranchOverlaySweepWorkflow`` — the refresh that needs no button (audit AF-63).

Run against a real time-skipping Temporal environment with a fake roster activity and a fake
child workflow registered under the real name, like the other workflow tests here. The bound on
HOW MUCH each project refreshes lives in graph-service and is proven in
``test_graph_service/test_branches.py``; what is left is what this workflow decides — that every
project's pass is STARTED, and that one bad project does not cost the fire.

What the bound held back — ``overlays_deferred`` / ``overlays_dormant`` — used to be summed
here, and summing it is precisely why the fire awaited every child it started. Measured on the
live stand that took about an hour against an hourly interval, and the schedule's ``SKIP``
policy dropped the next fire outright (audit AF-204). Each pass now journals its own row, so
those numbers are asserted where they are produced — ``test_sync_branches_workflow.py``.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from orchestrator_service.activities.project_poll import ProjectToAnalyze
from orchestrator_service.activities.sync_branches import (
    BranchSyncResult,
)
from orchestrator_service.workflow_ids import branch_sync_workflow_id
from orchestrator_service.workflows.branch_overlay_sweep import (
    BranchOverlaySweepInput,
    BranchOverlaySweepWorkflow,
)
from orchestrator_service.workflows.sync_branches import SyncBranchesInput
from temporalio import activity, workflow
from temporalio.client import WorkflowExecutionStatus
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-branch-overlay-sweep"

PID_A = "11111111-1111-1111-1111-111111111111"
PID_B = "22222222-2222-2222-2222-222222222222"


def _project(project_id: str) -> ProjectToAnalyze:
    """The REAL roster type, not a lookalike.

    Temporal validates an activity result against the annotation while DECODING it inside the
    workflow, and a mismatch fails the workflow TASK — which no `try/except` around the call can
    catch and which Temporal then retries forever. A stand-in dataclass would have made this
    test hang rather than fail (`activities/version_edges.py` documents the same trap).
    """
    return ProjectToAnalyze(
        project_id=project_id, provider="local", path="/tmp/x", languages=[],
        canonical_url="", default_branch="main", owner_id="", provider_project_id="",
        last_polled_sha="", company_id="",
    )


_roster: list[ProjectToAnalyze] = []
_swept: list[str] = []
_child_ids: list[str] = []
_results: dict[str, BranchSyncResult] = {}
_triggers: list[str] = []
_explode: set[str] = set()


@activity.defn(name="list_all_projects_for_analysis")
async def fake_roster() -> list[ProjectToAnalyze]:
    return list(_roster)


@workflow.defn(name="SyncBranchesWorkflow", sandboxed=False)
class FakeSyncBranchesWorkflow:
    """Stands in for the per-project sweep, under the real workflow name.

    ``sandboxed=False`` because this class lives in a TEST module: Temporal's workflow sandbox
    re-imports the defining module for every workflow task, and re-importing a pytest module
    (assertion rewriting, fixtures, the whole plugin machinery) hangs rather than fails. The
    fake does nothing that needs a sandbox — it appends to a list and returns a dataclass.
    """

    @workflow.run
    async def run(self, inp: SyncBranchesInput) -> BranchSyncResult:
        _swept.append(inp.project_id)
        _triggers.append(inp.trigger)
        _child_ids.append(workflow.info().workflow_id)
        if inp.project_id in _explode:
            # `ApplicationError`, not a bare `RuntimeError`: Temporal treats an arbitrary
            # exception as a workflow TASK failure and retries it forever, so a fake that
            # raised one would model "this project hangs" rather than "this project failed".
            msg = "clone unreadable"
            raise ApplicationError(msg)
        if _linger:
            # Blocks on a condition, NOT on a timer: the environment skips time whenever
            # nothing is runnable, so a `sleep` here would be skipped and the child would
            # complete before anyone could look at it. A condition that never becomes true is
            # what "still running" survives time-skipping as.
            await workflow.wait_condition(lambda: False)
        return _results.get(inp.project_id, BranchSyncResult())


@pytest.fixture(autouse=True)
def _reset() -> None:
    _roster.clear()
    _swept.clear()
    _child_ids.clear()
    _triggers.clear()
    _results.clear()
    _explode.clear()
    global _linger
    _linger = False


#: A whole sweep of two fake projects is sub-second. The wait exists to turn ONE specific
#: failure into a red test instead of a hung suite: if the workflow cannot DECODE the child's
#: result, Temporal fails the workflow task and retries it about once a minute forever — no
#: exception reaches the workflow, nothing fails, the run simply never ends. That is not
#: hypothetical here: the sweep did exactly that until its module imported the dataclass whose
#: nested field annotation Temporal resolves inside the sandbox.
_RUN_TIMEOUT_S = 30

#: When set, a fake pass never finishes — so "the fire returned while its children run" is a
#: fact the test can observe rather than a race it hopes to win.
_linger = False


async def _run() -> Any:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[BranchOverlaySweepWorkflow, FakeSyncBranchesWorkflow],
            activities=[fake_roster],
        )
        async with worker:
            return await asyncio.wait_for(
                env.client.execute_workflow(
                    BranchOverlaySweepWorkflow.run,
                    BranchOverlaySweepInput(),
                    id="branch-overlay-sweep-test",
                    task_queue=QUEUE,
                ),
                timeout=_RUN_TIMEOUT_S,
            )


async def _run_with_lingering_passes() -> tuple[Any, list[Any]]:
    """Run one fire whose passes never finish, and report what became of them.

    Two facts come out of it, and neither is a race:

    * the fire RETURNED while its children were still going. An awaited fire could not — it
      would sit until its own ceiling, which is precisely what an hour-long fire on an hourly
      schedule looks like on the stand.
    * the children were not TERMINATED. Temporal's default parent-close policy terminates a
      child when its parent closes, so a fire that stopped waiting without
      ``ParentClosePolicy.ABANDON`` would kill every pass it had just started and refresh
      nothing at all.

    The children are terminated deliberately at the end, so a blocked workflow does not
    outlive the environment that owns it.
    """
    global _linger
    _linger = True
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[BranchOverlaySweepWorkflow, FakeSyncBranchesWorkflow],
            activities=[fake_roster],
        )
        async with worker:
            result = await asyncio.wait_for(
                env.client.execute_workflow(
                    BranchOverlaySweepWorkflow.run,
                    BranchOverlaySweepInput(),
                    id="branch-overlay-sweep-test",
                    task_queue=QUEUE,
                ),
                timeout=_RUN_TIMEOUT_S,
            )
            statuses = []
            handles = [
                env.client.get_workflow_handle(branch_sync_workflow_id(pid))
                for pid in sorted(_swept)
            ]
            for handle in handles:
                statuses.append((await handle.describe()).status)
            for handle in handles:
                with contextlib.suppress(Exception):
                    await handle.terminate()
            return result, statuses


@pytest.mark.asyncio
class TestTheSweepReachesEveryProject:
    async def test_every_project_in_the_roster_gets_a_pass_started(self) -> None:
        """Read off the roster rather than a list here: a project created after this
        schedule was set up must be picked up without anybody editing anything."""
        _roster.extend([_project(PID_A), _project(PID_B)])

        result = await _run()

        assert sorted(_swept) == sorted([PID_A, PID_B])
        assert result.projects_started == 2

    async def test_the_fire_does_not_wait_for_the_passes_it_started(self) -> None:
        """The whole of AF-204: the fire returns while its passes are still going."""
        _roster.extend([_project(PID_A), _project(PID_B)])

        result, statuses = await _run_with_lingering_passes()

        assert result.projects_started == 2
        assert sorted(_swept) == sorted([PID_A, PID_B])
        assert WorkflowExecutionStatus.TERMINATED not in statuses

    async def test_the_pass_is_told_what_started_it(self) -> None:
        """The journal has to distinguish a scheduled pass from a human's click, or the
        screen reports the click as system freshness."""
        _roster.append(_project(PID_A))

        await _run()

        assert _triggers == ["sweep"]

    async def test_an_empty_roster_starts_nothing_and_says_so(self) -> None:
        result = await _run()
        assert (result.projects_started, _swept) == (0, [])

    async def test_one_broken_project_costs_one_project(self) -> None:
        """A poisoned project must not stop the others: the sweep is the only thing
        that keeps the rest of the install's branch answers honest."""
        _roster.extend([_project(PID_A), _project(PID_B)])
        _explode.add(PID_A)

        result = await _run()

        # The failure is in STARTING, and starting the poisoned project succeeds — it fails
        # later, on its own, and the fire is already gone. What this proves is the other
        # project still got its pass.
        assert result.projects_started == 2
        assert sorted(_swept) == sorted([PID_A, PID_B])


@pytest.mark.asyncio
class TestTheSweepIsTheRealWorkflowsContract:
    async def test_it_starts_the_same_run_the_button_starts(self) -> None:
        """Not a copy of the recompute chain, and not a rival of the button.

        The schedule and the branches screen have to drive the SAME workflow under the SAME
        deterministic id: two implementations would drift, and two ids would let a scheduled
        refresh race a human's one and have the loser's writes stick.
        """
        _roster.append(_project(PID_A))

        await _run()

        assert _child_ids == [branch_sync_workflow_id(PID_A)]

    async def test_a_pass_outlives_the_fire_that_started_it(self) -> None:
        """Without ``ParentClosePolicy.ABANDON`` Temporal terminates a child when its parent
        closes — so a fire that stopped waiting would kill every pass it just started and
        refresh nothing. The control for the assertion above, on one project."""
        _roster.append(_project(PID_A))

        _result, statuses = await _run_with_lingering_passes()

        assert statuses and WorkflowExecutionStatus.TERMINATED not in statuses


@pytest.mark.asyncio
class TestAPausedProject:
    """A project whose scheduled analysis is off gets no branch pass, and the fire says so
    (``settings.scheduled_analysis.enabled``, owner decision 2026-10-28). A pass rewrites the
    project's branch nodes and its journal; a frozen reference must keep them as they are."""

    async def test_it_gets_no_pass_and_is_named(self) -> None:
        frozen = _project(PID_A)
        frozen.scheduled_analysis = False
        _roster.extend([frozen, _project(PID_B)])
        result = await _run()
        assert _swept == [PID_B]
        assert result.paused == [PID_A]
        assert result.projects_started == 1
