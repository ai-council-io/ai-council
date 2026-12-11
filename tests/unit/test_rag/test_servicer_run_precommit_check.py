"""Tests for ``RagServiceImpl.run_pre_commit_check_for_task`` (T8.2.d.2.d)."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import RunPreCommitCheckForTaskRequest
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.dispatch_run_precommit_check import (
    PreCommitCheckDispatchError,
    PreCommitCheckResult,
)
from rag_service.servicer import RagServiceImpl


def _servicer(dispatcher: Any) -> RagServiceImpl:
    return RagServiceImpl(inner=MagicMock(), precommit_dispatcher=dispatcher)


def _req(**over: object) -> RunPreCommitCheckForTaskRequest:
    base: dict[str, object] = {
        "project_id": "p-1", "task_id": "t-1", "vm_id": "vm-1",
        "command": "make lint",
    }
    base.update(over)
    return RunPreCommitCheckForTaskRequest(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestRunPreCommitCheckForTask:
    async def test_threads_and_returns_result(self) -> None:
        captured: dict[str, object] = {}

        async def dispatcher(**kwargs: object) -> PreCommitCheckResult:
            captured.update(kwargs)
            return PreCommitCheckResult(exit_code=2, output="2 problems")

        resp = await _servicer(dispatcher).run_pre_commit_check_for_task(_req())
        assert captured == {"vm_id": "vm-1", "task_id": "t-1", "command": "make lint"}
        assert resp.exit_code == 2
        assert resp.output == "2 problems"

    async def test_nonzero_exit_is_200_not_grpc_error(self) -> None:
        async def dispatcher(**_kwargs: object) -> PreCommitCheckResult:
            return PreCommitCheckResult(exit_code=1, output="failed")

        resp = await _servicer(dispatcher).run_pre_commit_check_for_task(_req())
        assert resp.exit_code == 1  # normal result, no raise

    async def test_dispatch_error_maps_to_unavailable(self) -> None:
        dispatcher = AsyncMock(side_effect=PreCommitCheckDispatchError("agent offline"))
        with pytest.raises(GRPCError) as exc:
            await _servicer(dispatcher).run_pre_commit_check_for_task(_req())
        assert exc.value.status == GRPCStatus.UNAVAILABLE

    async def test_unexpected_maps_to_internal(self) -> None:
        dispatcher = AsyncMock(side_effect=RuntimeError("boom"))
        with pytest.raises(GRPCError) as exc:
            await _servicer(dispatcher).run_pre_commit_check_for_task(_req())
        assert exc.value.status == GRPCStatus.INTERNAL
