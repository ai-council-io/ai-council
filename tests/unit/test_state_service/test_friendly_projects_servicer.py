"""Unit tests for the friendly-projects servicer handlers (symmetric peer links)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    AddFriendlyProjectRequest,
    ListFriendlyProjectsRequest,
    RemoveFriendlyProjectRequest,
)
from state_service.models import Project
from state_service.servicer import StateServiceImpl

# Canonical ordering is by UUID value: A < B.
PROJECT_A = "11111111-1111-4111-8111-111111111111"
PROJECT_B = "22222222-2222-4222-8222-222222222222"
COMPANY = "99999999-9999-4999-8999-999999999999"
OTHER_COMPANY = "88888888-8888-4888-8888-888888888888"


def _project(project_id: str, *, company_id: str | None = COMPANY, name: str = "Proj") -> Project:
    # ``repositories=[]`` marks the relationship loaded-and-empty, so
    # ``_project_to_proto`` converts the detached row without lazy IO.
    return Project(
        id=project_id,
        name=name,
        company_id=company_id,
        owner_id="00000000-0000-4000-8000-000000000000",
        languages=[],
        repositories=[],
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    projects = {PROJECT_A: _project(PROJECT_A), PROJECT_B: _project(PROJECT_B)}
    repo = MagicMock()
    repo.get_project = AsyncMock(side_effect=lambda pid: projects.get(pid))
    repo.add_friendly_project = AsyncMock(return_value=True)
    repo.remove_friendly_project = AsyncMock(return_value=True)
    repo.list_friendly_projects = AsyncMock(return_value=[])
    repo.projects = projects
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestAddFriendlyProject:
    async def test_forwards_pair_to_repo_layer(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """The pair passes through as given — the repo layer owns (min, max) ordering."""
        await servicer.add_friendly_project(
            AddFriendlyProjectRequest(project_id=PROJECT_B, friend_project_id=PROJECT_A),
        )
        repo_mock.add_friendly_project.assert_awaited_once_with(PROJECT_B, PROJECT_A)

    async def test_uppercase_uuid_is_canonicalised(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Lowercasing at the boundary keeps Python's ``<`` in step with Postgres'."""
        await servicer.add_friendly_project(
            AddFriendlyProjectRequest(
                project_id=PROJECT_A.upper(), friend_project_id=PROJECT_B,
            ),
        )
        repo_mock.add_friendly_project.assert_awaited_once_with(PROJECT_A, PROJECT_B)

    async def test_duplicate_already_exists(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.add_friendly_project.return_value = False
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_friendly_project(
                AddFriendlyProjectRequest(
                    project_id=PROJECT_A, friend_project_id=PROJECT_B,
                ),
            )
        assert err.value.status == grpclib.const.Status.ALREADY_EXISTS

    async def test_self_friendship_invalid_argument(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_friendly_project(
                AddFriendlyProjectRequest(
                    project_id=PROJECT_A, friend_project_id=PROJECT_A,
                ),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.add_friendly_project.assert_not_awaited()

    @pytest.mark.parametrize("bad", ["", "not-a-uuid"])
    async def test_malformed_ids_invalid_argument(
        self, servicer: StateServiceImpl, bad: str,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_friendly_project(
                AddFriendlyProjectRequest(project_id=PROJECT_A, friend_project_id=bad),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_friend_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        ghost = "33333333-3333-4333-8333-333333333333"
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_friendly_project(
                AddFriendlyProjectRequest(project_id=PROJECT_A, friend_project_id=ghost),
            )
        assert err.value.status == grpclib.const.Status.NOT_FOUND
        repo_mock.add_friendly_project.assert_not_awaited()

    async def test_cross_company_invalid_argument(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.projects[PROJECT_B] = _project(PROJECT_B, company_id=OTHER_COMPANY)
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_friendly_project(
                AddFriendlyProjectRequest(
                    project_id=PROJECT_A, friend_project_id=PROJECT_B,
                ),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.add_friendly_project.assert_not_awaited()

    async def test_company_less_projects_may_be_friends(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Legacy rows with a NULL company_id are same-tenant with each other."""
        repo_mock.projects[PROJECT_A] = _project(PROJECT_A, company_id=None)
        repo_mock.projects[PROJECT_B] = _project(PROJECT_B, company_id=None)
        await servicer.add_friendly_project(
            AddFriendlyProjectRequest(project_id=PROJECT_A, friend_project_id=PROJECT_B),
        )
        repo_mock.add_friendly_project.assert_awaited_once()


@pytest.mark.asyncio
class TestRemoveFriendlyProject:
    async def test_forwards_pair_and_returns_flag(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.remove_friendly_project(
            RemoveFriendlyProjectRequest(
                project_id=PROJECT_B, friend_project_id=PROJECT_A,
            ),
        )
        assert resp.removed is True
        repo_mock.remove_friendly_project.assert_awaited_once_with(PROJECT_B, PROJECT_A)

    async def test_missing_pair_returns_false(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.remove_friendly_project.return_value = False
        resp = await servicer.remove_friendly_project(
            RemoveFriendlyProjectRequest(
                project_id=PROJECT_A, friend_project_id=PROJECT_B,
            ),
        )
        assert resp.removed is False

    async def test_deleted_project_is_not_an_error(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Unlink does not check existence — the FK cascade already removed the row."""
        ghost = "33333333-3333-4333-8333-333333333333"
        repo_mock.remove_friendly_project.return_value = False
        resp = await servicer.remove_friendly_project(
            RemoveFriendlyProjectRequest(project_id=PROJECT_A, friend_project_id=ghost),
        )
        assert resp.removed is False

    async def test_self_unlink_invalid_argument(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.remove_friendly_project(
                RemoveFriendlyProjectRequest(
                    project_id=PROJECT_A, friend_project_id=PROJECT_A,
                ),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestListFriendlyProjects:
    async def test_converts_rows_to_proto(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_friendly_projects.return_value = [
            _project(PROJECT_B, name="Friend"),
        ]
        resp = await servicer.list_friendly_projects(
            ListFriendlyProjectsRequest(project_id=PROJECT_A),
        )
        assert [(p.id, p.name) for p in resp.projects] == [(PROJECT_B, "Friend")]
        repo_mock.list_friendly_projects.assert_awaited_once_with(PROJECT_A)

    async def test_missing_project_id_invalid_argument(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.list_friendly_projects(
                ListFriendlyProjectsRequest(project_id=""),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT
