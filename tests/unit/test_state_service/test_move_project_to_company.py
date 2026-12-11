"""Unit tests for the ``MoveProjectToCompany`` RPC (ADR-041).

Moving a project relabels its ``company_id`` (and optionally its owner) so
listing and the visibility gate follow it to the target tenant. The servicer
handler owns only the mechanical, single-tenant validation: ids present, an
explicit new owner exists + is active, the project exists. Cross-service
concerns (target company existing, owner membership, dropping old roles) are
the api-gateway's and are tested there. Repo is a MagicMock here; the UPDATE
itself is exercised in the integration suite.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import MoveProjectToCompanyRequest
from state_service.models import Project, User
from state_service.servicer import StateServiceImpl


def _project(
    *, owner_id: str | None = "old-owner", company_id: str | None = "company-a",
) -> Project:
    now = datetime.now(UTC)
    return Project(
        id="proj-1",
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
        owner_id=owner_id,
        company_id=company_id,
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
    repo.update_project = AsyncMock(
        return_value=_project(company_id="company-b"),
    )
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestMoveProjectToCompany:
    async def test_writes_company_id_keeping_owner(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Empty new_owner_id → only company_id is written, owner untouched.
        repo_mock.get_project = AsyncMock(
            side_effect=[_project(), _project(company_id="company-b")],
        )
        resp = await servicer.move_project_to_company(
            MoveProjectToCompanyRequest(
                project_id="proj-1", new_company_id="company-b",
            ),
        )
        repo_mock.update_project.assert_awaited_once_with(
            "proj-1", company_id="company-b",
        )
        assert resp.project.id == "proj-1"
        assert resp.project.company_id == "company-b"

    async def test_writes_company_id_and_new_owner(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_project = AsyncMock(
            side_effect=[
                _project(),
                _project(company_id="company-b", owner_id="new-owner"),
            ],
        )
        resp = await servicer.move_project_to_company(
            MoveProjectToCompanyRequest(
                project_id="proj-1",
                new_company_id="company-b",
                new_owner_id="new-owner",
            ),
        )
        repo_mock.update_project.assert_awaited_once_with(
            "proj-1", company_id="company-b", owner_id="new-owner",
        )
        assert resp.project.company_id == "company-b"
        assert resp.project.owner_id == "new-owner"

    async def test_missing_project_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.move_project_to_company(
                MoveProjectToCompanyRequest(
                    project_id="", new_company_id="company-b",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.update_project.assert_not_awaited()

    async def test_missing_new_company_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.move_project_to_company(
                MoveProjectToCompanyRequest(
                    project_id="proj-1", new_company_id="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.update_project.assert_not_awaited()

    async def test_unknown_new_owner_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_user = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.move_project_to_company(
                MoveProjectToCompanyRequest(
                    project_id="proj-1",
                    new_company_id="company-b",
                    new_owner_id="ghost",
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
            await servicer.move_project_to_company(
                MoveProjectToCompanyRequest(
                    project_id="proj-1",
                    new_company_id="company-b",
                    new_owner_id="dormant",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.update_project.assert_not_awaited()

    async def test_empty_new_owner_skips_user_lookup(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Keeping the current owner must not require a user lookup.
        repo_mock.get_project = AsyncMock(
            side_effect=[_project(), _project(company_id="company-b")],
        )
        await servicer.move_project_to_company(
            MoveProjectToCompanyRequest(
                project_id="proj-1", new_company_id="company-b",
            ),
        )
        repo_mock.get_user.assert_not_awaited()

    async def test_missing_project_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_project = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.move_project_to_company(
                MoveProjectToCompanyRequest(
                    project_id="ghost", new_company_id="company-b",
                ),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND
        repo_mock.update_project.assert_not_awaited()
