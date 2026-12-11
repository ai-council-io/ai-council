"""Unit tests for the open authz-service company handlers (ADR-041, phase 1.1.a).

Creating, suspending and deleting a company belong to a build's extension (OC-5.3); their
tests live with it. The open build reads companies and renames its one company.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.authz.v1 import (
    GetCompanyRequest,
    GetServiceInfoRequest,
    ListCompaniesRequest,
    UpdateCompanyRequest,
)
from authz_service.models import Company
from authz_service.servicer import AuthzServiceImpl


@pytest.fixture(autouse=True)
def _no_nats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the NATS publish of cache invalidations so these unit tests stay hermetic."""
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


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.create_company = AsyncMock(return_value=_company())
    repo.get_company = AsyncMock(return_value=_company())
    repo.get_company_by_slug = AsyncMock(return_value=None)
    repo.list_companies = AsyncMock(return_value=([_company()], 1))
    repo.update_company = AsyncMock(return_value=_company(name="Renamed"))
    repo.soft_delete_company = AsyncMock(
        return_value=_company(status="deleted", deleted_at=datetime(2026, 2, 1, tzinfo=UTC)),
    )
    repo.ensure_builtin_roles = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> AuthzServiceImpl:
    return AuthzServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestGetServiceInfo:
    async def test_probe(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.get_service_info(GetServiceInfoRequest())
        assert resp.service_name == "authz-service"
        assert resp.contract_version


@pytest.mark.asyncio
class TestGetCompany:
    async def test_found(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.get_company(GetCompanyRequest(id="c-1"))
        assert resp.company.id == "c-1"

    async def test_not_found(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_company.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_company(GetCompanyRequest(id="missing"))
        assert exc.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestListCompanies:
    async def test_returns_page_and_total(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.list_companies(ListCompaniesRequest(offset=0, limit=10))
        assert resp.total == 1
        assert len(resp.companies) == 1

    async def test_default_limit_applied(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.list_companies(ListCompaniesRequest())  # limit unset → 0
        assert repo_mock.list_companies.await_args.kwargs["limit"] == 50

    async def test_negative_offset_clamped(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.list_companies(ListCompaniesRequest(offset=-5, limit=10))
        assert repo_mock.list_companies.await_args.kwargs["offset"] == 0


@pytest.mark.asyncio
class TestUpdateCompany:
    async def test_happy(self, servicer: AuthzServiceImpl, repo_mock: MagicMock) -> None:
        resp = await servicer.update_company(
            UpdateCompanyRequest(id="c-1", name="Renamed"),
        )
        assert resp.company.name == "Renamed"
        # An empty slug reaches the repo as None (unchanged), not "", and the open build
        # writes no status (OC-5.3: suspending belongs to the build's extension).
        assert repo_mock.update_company.await_args.kwargs["slug"] is None
        assert "status" not in repo_mock.update_company.await_args.kwargs
        # disk_root absent (proto3 optional unset) → None = leave unchanged.
        assert repo_mock.update_company.await_args.kwargs["disk_root"] is None

    async def test_disk_root_set(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.update_company(
            UpdateCompanyRequest(id="c-1", disk_root="acme/src"),
        )
        assert repo_mock.update_company.await_args.kwargs["disk_root"] == "acme/src"

    async def test_disk_root_cleared(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # ADR-041 phase 8.2: an explicitly-present empty string clears disk_root —
        # it must reach the repo as "" (not None, which would leave it unchanged).
        await servicer.update_company(UpdateCompanyRequest(id="c-1", disk_root=""))
        assert repo_mock.update_company.await_args.kwargs["disk_root"] == ""

    async def test_missing_id(self, servicer: AuthzServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_company(UpdateCompanyRequest(id=""))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_not_found(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_company.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.update_company(UpdateCompanyRequest(id="missing", name="x"))
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_rename_default_company_allowed(
        self, servicer: AuthzServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Non-destructive edits to the default company stay allowed.
        await servicer.update_company(UpdateCompanyRequest(
            id="00000000-0000-0000-0000-000000000001", name="Renamed Default",
        ))
        repo_mock.update_company.assert_awaited_once()


@pytest.mark.asyncio
class TestRepositoryMissing:
    async def test_company_op_without_repo_raises_internal(self) -> None:
        servicer = AuthzServiceImpl()  # no repository wired
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_company(GetCompanyRequest(id="c-1"))
        assert exc.value.status == grpclib.const.Status.INTERNAL
