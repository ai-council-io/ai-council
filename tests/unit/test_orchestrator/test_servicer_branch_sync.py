"""``OrchestratorServiceImpl.sync_project_branches`` (ADR-061, B1.5.b).

The only RPC in this service that waits for its workflow. The behaviour worth
pinning is what that costs: a bounded wait, an honest answer when the bound is
reached, and a second click that joins the running sweep instead of racing it.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import SyncProjectBranchesRequest
from orchestrator_service.activities.sync_branches import BranchSyncResult
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.sync_branches import SyncBranchesWorkflow
from temporalio.client import WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.exceptions import ApplicationError

pytestmark = pytest.mark.asyncio

PID = "11111111-1111-1111-1111-111111111111"


def _servicer_awaiting(
    result: Any,
) -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Servicer whose workflow handle resolves via ``result`` (a coroutine fn)."""
    handle = MagicMock()
    handle.result = result
    # What a real `start_workflow` handle carries: the id of the run it started or joined.
    handle.result_run_id = "run-0"
    client = MagicMock()
    client.start_workflow = AsyncMock(return_value=handle)
    return OrchestratorServiceImpl(temporal_client=client), client  # type: ignore[arg-type]


def _servicer(
    result: BranchSyncResult,
) -> tuple[OrchestratorServiceImpl, MagicMock]:
    return _servicer_awaiting(AsyncMock(return_value=result))


class TestSyncProjectBranches:
    async def test_it_answers_with_what_the_sweep_did(self) -> None:
        servicer, client = _servicer(
            BranchSyncResult(
                repos_synced=2,
                branches_upserted=11,
                edges_written=3,
                marked_deleted=1,
                refused=["web: empty branch report"],
                errors=["api: clone unreadable"],
            ),
        )

        resp = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5),
        )

        assert client.start_workflow.await_args.args[0] == SyncBranchesWorkflow.run
        assert resp.repos_synced == 2
        assert resp.branches_upserted == 11
        assert resp.edges_written == 3
        assert resp.marked_deleted == 1
        assert resp.refused == ["web: empty branch report"]
        assert resp.errors == ["api: clone unreadable"]
        assert resp.still_running is False
        assert resp.workflow_id == f"branch-sync-{PID}"

    async def test_a_second_click_joins_the_running_sweep(self) -> None:
        """Two concurrent sweeps of one project race each other's writes, and the
        loser's report — built from a clone read seconds earlier — is the one that
        sticks."""
        servicer, client = _servicer(BranchSyncResult())

        await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5),
        )

        kwargs = client.start_workflow.await_args.kwargs
        assert kwargs["id"] == f"branch-sync-{PID}"
        assert kwargs["id_conflict_policy"] is WorkflowIDConflictPolicy.USE_EXISTING

    async def test_outliving_the_budget_is_reported_not_raised(self) -> None:
        """The workflow keeps running. Failing the call would say the sweep died
        when it is still working, and the user would re-trigger it on top."""
        async def _never() -> BranchSyncResult:
            await asyncio.sleep(3600)
            raise AssertionError("unreachable")

        servicer, _client = _servicer_awaiting(_never)

        resp = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=1),
        )

        assert resp.still_running is True
        assert resp.workflow_id == f"branch-sync-{PID}"
        assert resp.repos_synced == 0

    async def test_a_zero_budget_means_server_picks(self) -> None:
        """proto3 cannot tell an unset field from a literal 0. Taking the zero at
        face value would report every sweep as still running the instant it
        started (the trap ``ListMergedMRs.limit`` already walked into)."""
        started = asyncio.Event()

        async def _slow_but_finite() -> BranchSyncResult:
            started.set()
            await asyncio.sleep(0.05)
            return BranchSyncResult(repos_synced=1)

        servicer, _client = _servicer_awaiting(_slow_but_finite)

        resp = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID),
        )

        assert started.is_set()
        assert resp.still_running is False
        assert resp.repos_synced == 1

    async def test_an_empty_project_id_is_rejected(self) -> None:
        servicer, _client = _servicer(BranchSyncResult())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.sync_project_branches(SyncProjectBranchesRequest())
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


class TestTheButtonLearnsHowThePassEnded:
    """A failed pass, and the run a caller follows (ADR-168).

    A pass that died during the wait used to leave the RPC as an unhandled WorkflowFailureError,
    which the screen could only read as "lost track of a pass that goes on"; and asking again
    started a NEW pass, so the screen went on saying "still running" about a run that no longer
    existed. The end-to-end half, against a real Temporal test server, is
    ``test_the_button_learns_that_its_pass_died.py``.
    """

    async def test_a_pass_that_fails_during_the_wait_is_reported_failed(self) -> None:
        sentence = (
            'the branch sweep went silent for 10 minutes while on "content merges: 1 of 239 '
            "targets (acme-develop)\" and was stopped, so this pass did not bring the project's "
            "branches up to date"
        )

        async def _dies() -> BranchSyncResult:
            raise WorkflowFailureError(cause=ApplicationError(sentence, non_retryable=True))

        servicer, client = _servicer_awaiting(_dies)
        client.start_workflow.return_value.result_run_id = "run-1"

        resp = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5),
        )

        assert resp.failed is True
        assert resp.failure == sentence
        assert resp.still_running is False
        assert resp.run_id == "run-1"

    async def test_every_answer_names_the_run_it_is_about(self) -> None:
        finished, client = _servicer(BranchSyncResult(repos_synced=1))
        client.start_workflow.return_value.result_run_id = "run-2"

        async def _never() -> BranchSyncResult:
            await asyncio.sleep(3600)
            raise AssertionError("unreachable")

        waiting, waiting_client = _servicer_awaiting(_never)
        waiting_client.start_workflow.return_value.result_run_id = "run-3"

        done = await finished.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5),
        )
        running = await waiting.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=1),
        )

        assert (done.run_id, done.failed) == ("run-2", False)
        assert (running.run_id, running.still_running) == ("run-3", True)

    async def test_following_a_run_waits_for_that_run_and_starts_nothing(self) -> None:
        handle = MagicMock()
        handle.result = AsyncMock(return_value=BranchSyncResult(repos_synced=1))
        client = MagicMock()
        client.start_workflow = AsyncMock()
        client.get_workflow_handle_for = MagicMock(return_value=handle)
        servicer = OrchestratorServiceImpl(temporal_client=client)  # type: ignore[arg-type]

        resp = await servicer.sync_project_branches(
            SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5, follow_run_id="run-7"),
        )

        client.start_workflow.assert_not_awaited()
        # Typed through the workflow's run method: a handle got by id alone decodes the result
        # as a dict, which the real-server test of a FINISHED followed run holds.
        client.get_workflow_handle_for.assert_called_once_with(
            SyncBranchesWorkflow.run, f"branch-sync-{PID}", run_id="run-7",
        )
        assert resp.repos_synced == 1
        assert resp.run_id == "run-7"

    async def test_following_a_run_temporal_does_not_know_is_the_callers_not_found(self) -> None:
        """A run id Temporal no longer holds — retention took it, or it never existed — is the
        caller's wrong id: NOT_FOUND, which the gateway answers 404, never the 500 an unhandled
        RPCError becomes. Anything else Temporal says stays what it is."""
        from temporalio.service import RPCError, RPCStatusCode  # noqa: PLC0415

        def _servicer_following(error: RPCError) -> OrchestratorServiceImpl:
            handle = MagicMock()
            handle.result = AsyncMock(side_effect=error)
            client = MagicMock()
            client.start_workflow = AsyncMock()
            client.get_workflow_handle_for = MagicMock(return_value=handle)
            return OrchestratorServiceImpl(temporal_client=client)  # type: ignore[arg-type]

        gone = _servicer_following(RPCError("workflow not found", RPCStatusCode.NOT_FOUND, b""))
        with pytest.raises(grpclib.GRPCError) as caught:
            await gone.sync_project_branches(
                SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5, follow_run_id="run-9"),
            )
        assert caught.value.status == grpclib.const.Status.NOT_FOUND
        assert "run-9" in (caught.value.message or "")

        down = _servicer_following(RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b""))
        with pytest.raises(RPCError):
            await down.sync_project_branches(
                SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5, follow_run_id="run-9"),
            )
