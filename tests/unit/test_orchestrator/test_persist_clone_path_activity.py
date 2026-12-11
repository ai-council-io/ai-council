"""Tests for ``orchestrator_service.activities.persist_clone_path`` (T2.5.d)."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    SetProjectLocalClonePathResponse,
)
from orchestrator_service.activities.persist_clone_path import (
    PersistClonePathResult,
    persist_local_clone_path,
)


def _stub(updated: bool) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.set_project_local_clone_path = AsyncMock(
        return_value=SetProjectLocalClonePathResponse(updated=updated),
    )
    channel = MagicMock()
    return stub, channel


@pytest.mark.asyncio
class TestPersistLocalClonePath:
    async def test_happy_path_returns_persisted_true(self) -> None:
        stub, channel = _stub(updated=True)
        with patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(stub, channel),
        ):
            out = await persist_local_clone_path("proj-1", "/clones/proj-1")
        assert out == PersistClonePathResult(persisted=True)
        channel.close.assert_called_once()
        stub.set_project_local_clone_path.assert_awaited_once()
        req = stub.set_project_local_clone_path.await_args.args[0]
        assert req.project_id == "proj-1"
        assert req.local_clone_path == "/clones/proj-1"

    async def test_missing_project_returns_persisted_false(self) -> None:
        # T2.5.a contract: deleted project mid-flight → updated=false,
        # NOT NotFound. Activity surfaces as persisted=false.
        stub, channel = _stub(updated=False)
        with patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(stub, channel),
        ):
            out = await persist_local_clone_path("proj-gone", "/clones/proj-gone")
        assert out == PersistClonePathResult(persisted=False)

    async def test_empty_project_id_raises(self) -> None:
        with pytest.raises(ValueError, match="project_id"):
            await persist_local_clone_path("", "/clones/x")

    async def test_empty_local_clone_path_raises(self) -> None:
        with pytest.raises(ValueError, match="local_clone_path"):
            await persist_local_clone_path("proj-1", "")
