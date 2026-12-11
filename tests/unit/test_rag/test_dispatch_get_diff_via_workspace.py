"""Tests for ``dispatch_get_diff_via_workspace`` (T-WD-011, ADR-034).

Drop-in replacement for the legacy ``dispatch_get_diff`` — these tests
mirror the legacy test pattern (mocked stub via injected factory) so
parity between the two paths is verifiable side-by-side.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskDiffRequest,
    GetTaskDiffResponse,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.dispatch_get_diff import GetDiffDispatchError
from rag_service.dispatch_get_diff_via_workspace import (
    dispatch_get_diff_via_workspace,
)


def _stub_factory(
    *,
    response: GetTaskDiffResponse | None = None,
    exc: BaseException | None = None,
):
    stub = MagicMock()
    if exc is not None:
        stub.get_task_diff = AsyncMock(side_effect=exc)
    else:
        stub.get_task_diff = AsyncMock(
            return_value=response or GetTaskDiffResponse(raw_diff="diff body"),
        )
    return lambda: stub, stub


@pytest.mark.asyncio()
class TestDispatchGetDiffViaWorkspace:
    async def test_happy_path_returns_raw_diff_string(self) -> None:
        factory, stub = _stub_factory(
            response=GetTaskDiffResponse(
                raw_diff="diff --git a/x b/x\n+x\n",
                head_sha="abc",
                working_tree_hash="wt",
            ),
        )
        out = await dispatch_get_diff_via_workspace(
            task_id="t-1",
            task_workspace_stub_factory=factory,
        )
        assert out == "diff --git a/x b/x\n+x\n"
        # Verify the request shape we sent.
        sent: GetTaskDiffRequest = stub.get_task_diff.await_args.args[0]
        assert sent.task_id == "t-1"
        assert sent.include_untracked is True
        assert sent.base_commit == ""

    async def test_threads_include_untracked_and_base_commit(self) -> None:
        factory, stub = _stub_factory()
        await dispatch_get_diff_via_workspace(
            task_id="t-1",
            include_untracked=False,
            base_commit="anchor-sha",
            task_workspace_stub_factory=factory,
        )
        sent: GetTaskDiffRequest = stub.get_task_diff.await_args.args[0]
        assert sent.include_untracked is False
        assert sent.base_commit == "anchor-sha"

    async def test_vm_id_is_accepted_but_ignored(self) -> None:
        # Signature symmetry with legacy dispatch_get_diff — vm_id
        # rides through call sites unchanged but task-workspace
        # derives it from the task row.
        factory, stub = _stub_factory()
        await dispatch_get_diff_via_workspace(
            vm_id="ignored-vm-uuid",
            task_id="t-1",
            task_workspace_stub_factory=factory,
        )
        # No vm_id field on GetTaskDiffRequest — verify just the
        # task_id was sent unchanged.
        sent: GetTaskDiffRequest = stub.get_task_diff.await_args.args[0]
        assert sent.task_id == "t-1"
        assert not hasattr(sent, "vm_id")

    async def test_empty_task_id_raises_dispatch_error(self) -> None:
        factory, stub = _stub_factory()
        with pytest.raises(GetDiffDispatchError, match="task_id is required"):
            await dispatch_get_diff_via_workspace(
                task_id="", task_workspace_stub_factory=factory,
            )
        stub.get_task_diff.assert_not_awaited()

    async def test_grpc_error_translated_to_dispatch_error(self) -> None:
        factory, _ = _stub_factory(
            exc=GRPCError(GRPCStatus.UNAVAILABLE, "task-workspace down"),
        )
        with pytest.raises(GetDiffDispatchError) as exc_info:
            await dispatch_get_diff_via_workspace(
                task_id="t-1", task_workspace_stub_factory=factory,
            )
        # Verbatim message rides through so the operator sees the
        # actual cause, not a generic «service unavailable».
        assert "UNAVAILABLE" in str(exc_info.value)
        assert "task-workspace down" in str(exc_info.value)

    async def test_unexpected_exception_translated_to_dispatch_error(self) -> None:
        factory, _ = _stub_factory(exc=RuntimeError("unexpected"))
        with pytest.raises(GetDiffDispatchError) as exc_info:
            await dispatch_get_diff_via_workspace(
                task_id="t-1", task_workspace_stub_factory=factory,
            )
        assert "unexpected" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Integration with suggest_commit_message_for_task — ensure the swap is
# transparent (test injection still works through the new helper).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
class TestSuggestCommitMessageGlueUsesNewHelper:
    async def test_default_get_diff_is_workspace_helper(self) -> None:
        # Sanity: the orchestration glue's default ``_get_diff`` resolves
        # to the new helper, not the legacy one — guards against a
        # silent regression where someone reverts the import.
        from rag_service import suggest_commit_message_for_task as module
        from rag_service.dispatch_get_diff_via_workspace import (
            dispatch_get_diff_via_workspace,
        )
        assert (
            module.dispatch_get_diff_via_workspace
            is dispatch_get_diff_via_workspace
        )
