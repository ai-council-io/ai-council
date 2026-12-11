"""Unit tests for the authz-service company_members handlers (ADR-041, phase 1.1.b)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    ListCompaniesForUserRequest,
    ListCompanyMembersRequest,
    RemoveCompanyMemberRequest,
    UpdateCompanyMemberRequest,
)
from authz_service.models import Company, CompanyMember
from authz_service.servicer import AuthzServiceImpl


@pytest.fixture(autouse=True)
def _no_nats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop membership mutations from issuing a real NATS publish (phase 2.3.b)."""
    monkeypatch.setattr(
        "authz_service.servicer.publish_permissions_changed", AsyncMock(),
    )


def _company(**kw: object) -> Company:
    defaults: dict[str, object] = {
        "id": "c-1",
        "name": "Acme",
        "slug": None,
        "status": "active",
        "created_by": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
        "deleted_at": None,
    }
    defaults.update(kw)
    return Company(**defaults)


def _member(**kw: object) -> CompanyMember:
    defaults: dict[str, object] = {
        "id": "m-1",
        "company_id": "c-1",
        "user_id": "u-1",
        "is_company_manager": False,
        "status": "active",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "deleted_at": None,
    }
    defaults.update(kw)
    return CompanyMember(**defaults)


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.get_company = AsyncMock(return_value=_company())
    repo.add_company_member = AsyncMock(return_value=_member())
    repo.update_company_member = AsyncMock(
        return_value=_member(is_company_manager=True, status="suspended"),
    )
    repo.remove_company_member = AsyncMock(
        return_value=_member(deleted_at=datetime(2026, 2, 1, tzinfo=UTC)),
    )
    repo.list_company_members = AsyncMock(return_value=[_member()])
    repo.list_companies_for_user = AsyncMock(
        return_value=[(_member(is_company_manager=True), _company())],
    )
    repo.assign_full_access = AsyncMock(return_value=None)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> AuthzServiceImpl:
    return AuthzServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestAddCompanyMember:
    async def test_happy(self, servicer: AuthzServiceImpl, repo_mock: MagicMock) -> None:
        resp = await servicer.add_company_member(
            AddCompanyMemberRequest(company_id="c-1", user_id="u-1", is_company_manager=True),
        )
        assert resp.member.user_id == "u-1"
        repo_mock.add_company_member.assert_awaited_once_with(
            company_id="c-1", user_id="u-1", is_company_manager=True,
        )
        # phase 2.4-rev: a new member gets NO roles by default (strict default-deny);
        # Full Access is never auto-assigned.
        repo_mock.assign_full_access.assert_not_awaited()

    async def test_missing_ids(self, servicer: AuthzServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.add_company_member(AddCompanyMemberRequest(company_id="c-1"))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_company_missing(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_company.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.add_company_member(
                AddCompanyMemberRequest(company_id="missing", user_id="u-1"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND
        repo_mock.add_company_member.assert_not_awaited()

    async def test_company_deleted_rejected(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_company.return_value = _company(status="deleted")
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.add_company_member(
                AddCompanyMemberRequest(company_id="c-1", user_id="u-1"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestUpdateCompanyMember:
    async def test_happy(self, servicer: AuthzServiceImpl, repo_mock: MagicMock) -> None:
        resp = await servicer.update_company_member(
            UpdateCompanyMemberRequest(
                company_id="c-1", user_id="u-1", is_company_manager=True, status="suspended",
            ),
        )
        assert resp.member.is_company_manager is True
        assert resp.member.status == "suspended"

    async def test_unset_manager_flag_passes_none(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # is_company_manager omitted → proto optional is None → unchanged.
        await servicer.update_company_member(
            UpdateCompanyMemberRequest(company_id="c-1", user_id="u-1", status="active"),
        )
        assert repo_mock.update_company_member.await_args.kwargs["is_company_manager"] is None
        assert repo_mock.update_company_member.await_args.kwargs["status"] == "active"

    async def test_invalid_status(self, servicer: AuthzServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_company_member(
                UpdateCompanyMemberRequest(company_id="c-1", user_id="u-1", status="deleted"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_not_found(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_company_member.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_company_member(
                UpdateCompanyMemberRequest(company_id="c-1", user_id="missing", status="active"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestRemoveCompanyMember:
    async def test_happy(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.remove_company_member(
            RemoveCompanyMemberRequest(company_id="c-1", user_id="u-1"),
        )
        assert resp.member.deleted_at.seconds > 0

    async def test_not_found(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.remove_company_member.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.remove_company_member(
                RemoveCompanyMemberRequest(company_id="c-1", user_id="missing"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestListing:
    async def test_list_company_members(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.list_company_members(
            ListCompanyMembersRequest(company_id="c-1"),
        )
        assert len(resp.members) == 1
        assert resp.members[0].company_id == "c-1"

    async def test_list_companies_for_user(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.list_companies_for_user(
            ListCompaniesForUserRequest(user_id="u-1"),
        )
        assert len(resp.memberships) == 1
        view = resp.memberships[0]
        assert view.company.id == "c-1"
        assert view.is_company_manager is True
        assert view.member_status == "active"

    async def test_list_companies_for_user_requires_id(
        self, servicer: AuthzServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_companies_for_user(ListCompaniesForUserRequest(user_id=""))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
