"""Tests for the ``update_task_state`` activity (T4.2.b)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    Task as ProtoTask,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateTaskResponse,
)
from orchestrator_service.activities.update_task import (
    UpdateTaskStateResult,
    update_task_state,
)

from tests.unit.grpc_stub_seam import fake_create_stub


def _patch_channel(stub_response: UpdateTaskResponse | BaseException):  # noqa: ANN202
    mock_stub_class = MagicMock()
    mock_stub = MagicMock()
    if isinstance(stub_response, BaseException):
        mock_stub.update_task = AsyncMock(side_effect=stub_response)
    else:
        mock_stub.update_task = AsyncMock(return_value=stub_response)
    mock_stub_class.return_value = mock_stub
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.update_task.create_stub",
            side_effect=fake_create_stub(
                StateServiceStub=mock_stub, channel=mock_channel,
            ),
        ),
        mock_stub,
        mock_channel,
    )


def _patch_settings():  # noqa: ANN202
    return patch(
        "orchestrator_service.activities.update_task.settings",
        MagicMock(state_service_host="state-service:50054"),
    )


def _make_response(
    *, status: str = "analyzing",
    base_commit: str = "abcd",
    stand_path: str = "/tmp/task-1",
) -> UpdateTaskResponse:
    return UpdateTaskResponse(
        task=ProtoTask(
            id="task-1",
            user_id="user-1",
            project_id="project-1",
            vm_id="vm-1",
            branch="main",
            base_commit=base_commit,
            stand_path=stand_path,
            status=status,
            backend_config_json="{}",
            created_at=0,
            updated_at=0,
        ),
    )


@pytest.mark.asyncio
class TestUpdateTaskActivity:
    async def test_happy_path_returns_view(self) -> None:
        patch_stub, mock_stub, mock_channel = _patch_channel(
            _make_response(),
        )
        with _patch_settings(), patch_stub:
            result = await update_task_state(
                "task-1", status="analyzing",
                base_commit="abcd", stand_path="/tmp/task-1",
            )
        assert isinstance(result, UpdateTaskStateResult)
        assert result.status == "analyzing"
        assert result.base_commit == "abcd"
        assert result.stand_path == "/tmp/task-1"
        # Channel closed even on the happy path.
        mock_channel.close.assert_called_once()
        mock_stub.update_task.assert_awaited_once()

    async def test_forwards_empty_strings_unchanged(self) -> None:
        """Empty-string args reach the proto unchanged so the servicer can
        do the empty→None translation (T4.2.a contract)."""
        patch_stub, mock_stub, _ = _patch_channel(_make_response())
        with _patch_settings(), patch_stub:
            await update_task_state("task-1", status="active")
        call = mock_stub.update_task.await_args.args[0]
        assert call.task_id == "task-1"
        assert call.status == "active"
        assert call.base_commit == ""
        assert call.stand_path == ""

    async def test_empty_task_id_raises_before_rpc(self) -> None:
        # No patches needed — the guard fires before the channel is opened.
        with pytest.raises(ValueError, match="task_id is required"):
            await update_task_state("")

    async def test_channel_closed_on_grpc_error(self) -> None:
        """Channel must close even when the stub raises — otherwise we leak
        connections under sustained state-service downtime."""
        patch_stub, _, mock_channel = _patch_channel(
            RuntimeError("simulated gRPC failure"),
        )
        with (
            _patch_settings(),
            patch_stub,
            pytest.raises(RuntimeError, match="simulated gRPC failure"),
        ):
            await update_task_state("task-1", status="analyzing")
        mock_channel.close.assert_called_once()

    async def test_not_found_translates_to_non_retryable_application_error(
        self,
    ) -> None:
        """state-service NOT_FOUND → ApplicationError(TaskNotFound, non_retryable).

        Temporal's retry machinery respects ``non_retryable=True`` and
        stops immediately instead of burning the retry budget — the
        lifecycle workflow then translates the error into a clean
        ``deleted`` exit instead of a Failed workflow.
        """
        import grpclib
        from orchestrator_service.activities.update_task import (
            TASK_NOT_FOUND_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        not_found = grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, "task gone",
        )
        patch_stub, _, mock_channel = _patch_channel(not_found)
        with (
            _patch_settings(),
            patch_stub,
            pytest.raises(ApplicationError) as exc_info,
        ):
            await update_task_state("task-1", status="completed")

        assert exc_info.value.non_retryable is True
        assert exc_info.value.type == TASK_NOT_FOUND_ERROR_TYPE
        # Channel still closed even though we re-raised.
        mock_channel.close.assert_called_once()

    async def test_non_not_found_grpc_error_still_propagates(self) -> None:
        """INVALID_ARGUMENT etc. keep the original grpclib.GRPCError type.

        Only NOT_FOUND gets rewrapped as non-retryable; other errors
        continue to flow through Temporal's default retry logic.
        """
        import grpclib

        invalid = grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "bad status",
        )
        patch_stub, _, _ = _patch_channel(invalid)
        with (
            _patch_settings(),
            patch_stub,
            pytest.raises(grpclib.GRPCError) as exc_info,
        ):
            await update_task_state("task-1", status="bogus")
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestRepoStateForwarding:
    """ADR-046 (M5.1): repo_state_json must reach the wire request.

    Regression guard — the original wiring accepted the argument but
    silently dropped it before the RPC (caught only by the live e2e).
    """

    async def test_repo_state_json_lands_on_the_request(self) -> None:
        patch_stub, mock_stub, _ = _patch_channel(_make_response())
        state = '{"api": {"base_commit": "sha-a", "base_branch": "main"}}'
        with _patch_settings(), patch_stub:
            await update_task_state(
                "task-1", status="analyzing",
                base_commit="sha-a", stand_path="/tmp/task-1",
                repo_state_json=state,
            )
        request = mock_stub.update_task.await_args.args[0]
        assert request.repo_state_json == state
