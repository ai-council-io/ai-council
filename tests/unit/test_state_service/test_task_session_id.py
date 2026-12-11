"""Unit tests for ``SetTaskSessionId`` RPC + Task.session_id (P6.5, T6.10.e).

Covers:

* ``_task_to_proto`` surfaces ``session_id`` (NULL → empty string).
* ``StateServiceImpl.set_task_session_id`` validation (empty task_id,
  oversize session_id).
* Empty-string clears the column (NULL at the DB layer).
* Repo's ``set_task_session_id`` returns ``False`` on missing row —
  servicer surfaces ``updated=False`` (no NOT_FOUND, parallel to
  ``set_task_mr`` / ``set_project_last_polled_sha``).
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import SetTaskSessionIdRequest
from state_service.models import Task
from state_service.servicer import StateServiceImpl
from state_service.task_rpcs import _task_to_proto


def _task(*, session_id: str | None = None) -> Task:
    now = datetime.now(UTC)
    return Task(
        id="task-1",
        user_id="user-1",
        project_id="proj-1",
        vm_id="vm-1",
        branch="feature/x",
        base_commit=None,
        stand_path=None,
        status="active",
        backend_config={},
        created_at=now,
        updated_at=now,
        session_id=session_id,
    )


class TestTaskToProtoSurfacesSessionId:
    def test_session_id_set(self) -> None:
        proto = _task_to_proto(_task(session_id="sess-claude-abc-1234"))
        assert proto.session_id == "sess-claude-abc-1234"

    def test_session_id_null_becomes_empty(self) -> None:
        proto = _task_to_proto(_task(session_id=None))
        assert proto.session_id == ""


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    # Default happy path — repo confirms a row was updated.
    repo.set_task_session_id = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    impl = StateServiceImpl.__new__(StateServiceImpl)
    impl._repo = repo_mock  # type: ignore[attr-defined]  # bypass __init__ DB connect
    return impl


@pytest.mark.asyncio
class TestSetTaskSessionId:
    async def test_persists_session_id(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.set_task_session_id(
            SetTaskSessionIdRequest(
                task_id="task-1", session_id="sess-claude-abc-1234",
            ),
        )
        assert resp.updated is True
        repo_mock.set_task_session_id.assert_awaited_once_with(
            "task-1", "sess-claude-abc-1234",
        )

    async def test_empty_session_id_clears_to_null(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Empty string at the wire layer maps to ``None`` at the repo
        layer, which becomes NULL at the DB.  This is the re-clone
        eviction path (T2.6)."""
        resp = await servicer.set_task_session_id(
            SetTaskSessionIdRequest(task_id="task-1", session_id=""),
        )
        assert resp.updated is True
        repo_mock.set_task_session_id.assert_awaited_once_with("task-1", None)

    async def test_missing_row_returns_updated_false(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.set_task_session_id = AsyncMock(return_value=False)
        resp = await servicer.set_task_session_id(
            SetTaskSessionIdRequest(task_id="missing", session_id="x"),
        )
        # No NOT_FOUND — same shape as set_task_mr / set_project_last_polled_sha.
        assert resp.updated is False

    async def test_missing_task_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_session_id(
                SetTaskSessionIdRequest(task_id="", session_id="x"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_oversize_session_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_session_id(
                SetTaskSessionIdRequest(
                    task_id="task-1",
                    session_id="x" * 129,  # exceeds VARCHAR(128)
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
