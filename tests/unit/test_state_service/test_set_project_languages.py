"""Unit tests for the ``SetProjectLanguages`` RPC (ADR-040).

The analysis workflow back-fills ``projects.languages`` from the cloned tree so
language-dependent routing — chiefly the scan-service flavor (``cli`` vs
``dotnet``) — sees a forge project's real languages. These tests cover the
servicer's input validation and that it threads results through the repository
(mirrors the polled/batch-sha setter tests).
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import SetProjectLanguagesRequest
from state_service.models import Project
from state_service.servicer import StateServiceImpl


def _project() -> Project:
    now = datetime.now(UTC)
    return Project(
        id="proj-1",
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.set_project_languages = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestSetProjectLanguages:
    async def test_forwards_to_repository_and_returns_updated_true(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.set_project_languages(
            SetProjectLanguagesRequest(
                project_id="proj-1", languages=["csharp", "typescript"],
            ),
        )
        repo_mock.set_project_languages.assert_awaited_once_with(
            "proj-1", ["csharp", "typescript"],
        )
        assert resp.updated is True

    async def test_returns_updated_false_when_repo_did_not_match(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Project deleted mid-run — the workflow's best-effort detection step
        # tolerates this without an error (NOT_FOUND is not raised).
        repo_mock.set_project_languages.return_value = False
        resp = await servicer.set_project_languages(
            SetProjectLanguagesRequest(project_id="gone", languages=["python"]),
        )
        assert resp.updated is False

    async def test_rejects_empty_project_id(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_languages(
                SetProjectLanguagesRequest(project_id="", languages=["python"]),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.set_project_languages.assert_not_awaited()

    async def test_rejects_empty_languages(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Empty list would silently wipe a populated column — the only caller
        # never sends one, so it is a caller bug, not a "clear" request.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_languages(
                SetProjectLanguagesRequest(project_id="proj-1", languages=[]),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.set_project_languages.assert_not_awaited()
