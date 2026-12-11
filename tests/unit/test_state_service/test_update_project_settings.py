"""Unit tests for ``UpdateProjectSettings`` RPC + ``_project_to_proto``
settings_json surface (ADR-035, T8.2.d.2.a).

The repository merge (Postgres JSONB) is exercised in
``tests/integration/test_state_postgres.py``; here we cover the servicer
handler (validation, JSON parsing, NOT_FOUND) + the proto mapper.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import UpdateProjectSettingsRequest
from state_service.models import Project
from state_service.project_wire import _project_to_proto
from state_service.servicer import StateServiceImpl


def _project(*, settings: dict | None = None) -> Project:
    now = datetime.now(UTC)
    return Project(
        id="proj-1",
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
        settings=settings,
    )


class TestProjectToProtoSettings:
    def test_serialises_settings_to_json(self) -> None:
        orm = _project(settings={"precommit": {"lint_command": "make lint"}})
        proto = _project_to_proto(orm)
        assert proto.settings_json == '{"precommit": {"lint_command": "make lint"}}'

    def test_none_settings_becomes_empty_object(self) -> None:
        proto = _project_to_proto(_project(settings=None))
        assert proto.settings_json == "{}"


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.update_project_settings = AsyncMock(
        return_value=_project(settings={"precommit": {"lint_command": "x"}}),
    )
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestUpdateProjectSettings:
    async def test_parses_patch_and_threads_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.update_project_settings(
            UpdateProjectSettingsRequest(
                project_id="proj-1",
                settings_json='{"precommit": {"lint_command": "x"}}',
            ),
        )
        repo_mock.update_project_settings.assert_awaited_once_with(
            "proj-1", {"precommit": {"lint_command": "x"}},
        )
        assert resp.project.id == "proj-1"
        assert "lint_command" in resp.project.settings_json

    async def test_empty_settings_json_is_empty_patch(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.update_project_settings(
            UpdateProjectSettingsRequest(project_id="proj-1", settings_json=""),
        )
        repo_mock.update_project_settings.assert_awaited_once_with("proj-1", {})

    async def test_missing_project_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_project_settings(
                UpdateProjectSettingsRequest(project_id="", settings_json="{}"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_malformed_json_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_project_settings(
                UpdateProjectSettingsRequest(project_id="proj-1", settings_json="{bad"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_non_object_patch_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_project_settings(
                UpdateProjectSettingsRequest(project_id="proj-1", settings_json="[1,2]"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_not_found_when_repo_returns_none(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_project_settings = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_project_settings(
                UpdateProjectSettingsRequest(project_id="ghost", settings_json="{}"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND
