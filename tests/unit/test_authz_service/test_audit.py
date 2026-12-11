"""authz_audit emission on mutations + sampled denials (ADR-041 §3.2, phase 10.1).

Every authorization mutation appends an audit row; a sample of denied
permission checks is recorded too. Auditing is best-effort — a failing audit
must never fail the mutation it records.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    AssignRoleRequest,
    CheckPermissionRequest,
    PermissionCheck,
    RemoveCompanyMemberRequest,
)
from authz_service.config import settings
from authz_service.models import Company, CompanyMember, Permission, Role
from authz_service.servicer import AuthzServiceImpl


@pytest.fixture(autouse=True)
def _no_nats(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("authz_service.servicer.publish_permissions_changed", AsyncMock())


@pytest.fixture(autouse=True)
def _audit_all_denials(monkeypatch: pytest.MonkeyPatch) -> None:
    # Deterministic: record every denial in tests regardless of env config.
    monkeypatch.setattr(settings, "audit_denial_sample_rate", 1.0)


def _company(**kw: object) -> Company:
    d: dict[str, object] = {
        "id": "c-1", "name": "Acme", "slug": None, "status": "active",
        "created_by": None, "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC), "deleted_at": None,
    }
    d.update(kw)
    return Company(**d)


def _member(**kw: object) -> CompanyMember:
    d: dict[str, object] = {
        "id": "m-1", "company_id": "c-1", "user_id": "u-1",
        "is_company_manager": False, "status": "active",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC), "deleted_at": None,
    }
    d.update(kw)
    return CompanyMember(**d)


def _role(**kw: object) -> Role:
    d: dict[str, object] = {
        "id": "r-1", "company_id": "c-1", "name": "Dev", "description": "",
        "is_system": False, "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC), "deleted_at": None,
    }
    d.update(kw)
    return Role(**d)


def _perm() -> Permission:
    return Permission(
        id="p-1", role_id="r-1", resource_type="settings", scope_id="",
        feature="vms", action="edit", effect=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _repo() -> MagicMock:
    repo = MagicMock()
    repo.record_audit = AsyncMock()
    repo.get_company_by_slug = AsyncMock(return_value=None)
    repo.ensure_builtin_roles = AsyncMock(return_value=[])
    repo.get_company = AsyncMock(return_value=_company())
    repo.get_company_member = AsyncMock(return_value=None)
    repo.add_company_member = AsyncMock(return_value=_member())
    repo.count_active_company_members = AsyncMock(return_value=0)
    repo.remove_company_member = AsyncMock(
        return_value=_member(deleted_at=datetime(2026, 2, 1, tzinfo=UTC)),
    )
    repo.set_permission = AsyncMock(return_value=_perm())
    repo.get_role = AsyncMock(return_value=_role())
    repo.list_role_user_ids = AsyncMock(return_value=[])
    repo.assign_role = AsyncMock()
    repo.list_role_ids_for_user = AsyncMock(return_value=[])
    repo.list_permissions_for_roles = AsyncMock(return_value=[])
    return repo


def _kinds(repo: MagicMock) -> list[str]:
    return [c.kwargs["kind"] for c in repo.record_audit.await_args_list]


@pytest.mark.asyncio
class TestMutationAudit:
    async def test_assign_role_audited(self) -> None:
        repo = _repo()
        servicer = AuthzServiceImpl(repo)
        await servicer.assign_role(AssignRoleRequest(role_id="r-1", user_id="u-1"))
        assert "role.assign" in _kinds(repo)

    async def test_actor_propagated_from_request(self) -> None:
        # ADR-041 phase 10.1.b: the gateway-stamped actor_user_id lands in the audit.
        repo = _repo()
        servicer = AuthzServiceImpl(repo)
        await servicer.assign_role(
            AssignRoleRequest(role_id="r-1", user_id="u-1", actor_user_id="mgr-7"),
        )
        assert repo.record_audit.await_args.kwargs["actor_user_id"] == "mgr-7"

    async def test_remove_member_audited(self) -> None:
        repo = _repo()
        servicer = AuthzServiceImpl(repo)
        await servicer.remove_company_member(
            RemoveCompanyMemberRequest(company_id="c-1", user_id="u-1"),
        )
        assert "member.remove" in _kinds(repo)

    async def test_add_member_audited(self) -> None:
        repo = _repo()
        servicer = AuthzServiceImpl(repo)
        await servicer.add_company_member(
            AddCompanyMemberRequest(company_id="c-1", user_id="u-1"),
        )
        assert "member.add" in _kinds(repo)

    async def test_audit_failure_does_not_break_mutation(self) -> None:
        repo = _repo()
        repo.record_audit = AsyncMock(side_effect=RuntimeError("audit db down"))
        servicer = AuthzServiceImpl(repo)
        # The mutation must still succeed despite the audit failure.
        resp = await servicer.add_company_member(
            AddCompanyMemberRequest(company_id="c-1", user_id="u-1"),
        )
        assert resp.member.user_id == "u-1"


def _check_req(**kw: object) -> CheckPermissionRequest:
    return CheckPermissionRequest(
        user_id="u-1", company_id="c-1",
        check=PermissionCheck(
            resource_type="settings", scope_id="", feature="vms", action="edit",
        ),
        **kw,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
class TestDenialAudit:
    async def test_not_a_member_denial_audited(self) -> None:
        repo = _repo()
        repo.get_company_member = AsyncMock(return_value=None)
        servicer = AuthzServiceImpl(repo)
        resp = await servicer.check_permission(_check_req())
        assert resp.allowed is False
        assert "permission.denied" in _kinds(repo)

    async def test_lattice_deny_audited(self) -> None:
        repo = _repo()
        repo.get_company_member = AsyncMock(return_value=_member())  # active, not manager
        servicer = AuthzServiceImpl(repo)
        resp = await servicer.check_permission(_check_req())
        assert resp.allowed is False  # no grants → default-deny
        assert "permission.denied" in _kinds(repo)

    async def test_manager_allow_not_audited(self) -> None:
        repo = _repo()
        repo.get_company_member = AsyncMock(return_value=_member(is_company_manager=True))
        servicer = AuthzServiceImpl(repo)
        resp = await servicer.check_permission(_check_req())
        assert resp.allowed is True
        repo.record_audit.assert_not_awaited()

    async def test_sample_rate_zero_skips_denial(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "audit_denial_sample_rate", 0.0)
        repo = _repo()
        repo.get_company_member = AsyncMock(return_value=None)
        servicer = AuthzServiceImpl(repo)
        await servicer.check_permission(_check_req())
        repo.record_audit.assert_not_awaited()

    async def test_denial_metric_incremented_even_when_audit_sampled_out(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # ADR-041 phase 10.3: the Prometheus counter is bumped on EVERY denial,
        # independent of the audit sample rate (here 0 → no audit row).
        from prometheus_client import REGISTRY

        def _value() -> float:
            v = REGISTRY.get_sample_value(
                "ai_council_authz_permission_denied_total", {"reason": "lattice_deny"},
            )
            return v or 0.0

        monkeypatch.setattr(settings, "audit_denial_sample_rate", 0.0)
        repo = _repo()
        repo.get_company_member = AsyncMock(return_value=_member())  # active, not manager
        servicer = AuthzServiceImpl(repo)
        before = _value()
        await servicer.check_permission(_check_req())
        assert _value() == before + 1
        repo.record_audit.assert_not_awaited()  # audit sampled out, metric still counted
