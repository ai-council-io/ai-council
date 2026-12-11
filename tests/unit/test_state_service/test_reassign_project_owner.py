"""Unit tests for the ``ReassignProjectOwner`` RPC (M6).

A project's ``owner_id`` drives background sweeps (analysis + commit-poll
clone under the owner's per-user forge credentials). When an owner is
deactivated/deleted their projects go ownerless and silently stop updating;
this RPC lets an admin reassign ownership. Here we cover the servicer handler
(validation, active-owner check, NOT_FOUND, write) with a MagicMock repo;
the repository UPDATE itself is exercised in the integration suite.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import ReassignProjectOwnerRequest
from state_service.models import Project, User
from state_service.servicer import StateServiceImpl


def _project(*, owner_id: str | None = "old-owner") -> Project:
    now = datetime.now(UTC)
    return Project(
        id="proj-1",
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
        owner_id=owner_id,
    )


def _user(*, user_id: str = "new-owner", is_active: bool = True) -> User:
    return User(
        id=user_id,
        email=f"{user_id}@example.com",
        name=user_id,
        role="user",
        is_active=is_active,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.get_user = AsyncMock(return_value=_user())
    repo.get_project = AsyncMock(return_value=_project())
    repo.update_project = AsyncMock(return_value=_project(owner_id="new-owner"))
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestReassignProjectOwner:
    async def test_writes_owner_id_and_returns_project(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # After the write, the re-fetch returns the row with the new owner.
        repo_mock.get_project = AsyncMock(
            side_effect=[_project(), _project(owner_id="new-owner")],
        )
        resp = await servicer.reassign_project_owner(
            ReassignProjectOwnerRequest(
                project_id="proj-1", new_owner_id="new-owner",
            ),
        )
        repo_mock.update_project.assert_awaited_once_with(
            "proj-1", owner_id="new-owner",
        )
        assert resp.project.id == "proj-1"
        assert resp.project.owner_id == "new-owner"

    async def test_missing_project_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.reassign_project_owner(
                ReassignProjectOwnerRequest(project_id="", new_owner_id="x"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.update_project.assert_not_awaited()

    async def test_missing_new_owner_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.reassign_project_owner(
                ReassignProjectOwnerRequest(project_id="proj-1", new_owner_id=""),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.update_project.assert_not_awaited()

    async def test_unknown_new_owner_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_user = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.reassign_project_owner(
                ReassignProjectOwnerRequest(
                    project_id="proj-1", new_owner_id="ghost",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "not found or inactive" in (exc.value.message or "")
        repo_mock.update_project.assert_not_awaited()

    async def test_inactive_new_owner_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_user = AsyncMock(return_value=_user(is_active=False))
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.reassign_project_owner(
                ReassignProjectOwnerRequest(
                    project_id="proj-1", new_owner_id="dormant",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.update_project.assert_not_awaited()

    async def test_missing_project_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_project = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.reassign_project_owner(
                ReassignProjectOwnerRequest(
                    project_id="ghost", new_owner_id="new-owner",
                ),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND
        repo_mock.update_project.assert_not_awaited()
