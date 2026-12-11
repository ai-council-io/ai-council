"""The company filter every tenant-scoped LIST endpoint must use (ADR-041).

Before this existed the rule was re-derived per endpoint as
``"" if is_admin else company_id``, and an empty ``company_id`` means "no
filter" downstream — so a platform admin's project list ignored the active
company entirely while their VM list honoured it. Switching company changed the
VM page and did nothing to the dashboard, and an admin working "inside" Acme
Corp was shown 12 Acme projects mixed with 9 from another tenant.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from ai_council_shared.tenant_scope import TenantScope
from api_gateway.dependencies import (
    list_tenant_scope,
    may_list_across_companies,
)


def _request(*, role: str = "user", company_id: str = "c-1") -> MagicMock:
    req = MagicMock()
    req.state.user_role = role
    req.state.company_id = company_id
    return req


class TestListTenantScope:
    def test_scopes_a_regular_caller_to_their_active_company(self) -> None:
        assert list_tenant_scope(_request(company_id="c-1")) == TenantScope(company_id="c-1")

    def test_scopes_a_platform_admin_the_same_way(self) -> None:
        """The active company is the lens. Admin privilege means an admin may
        ENTER any company — not see every company at once. This is what
        ``list_vms`` already did; projects and the dashboard did not."""
        assert list_tenant_scope(
            _request(role="admin", company_id="c-1"),
        ) == TenantScope(company_id="c-1")

    def test_no_active_company_fails_closed(self) -> None:
        """`None`, never a scope object. Callers must branch on None and return
        an empty list; since ADR-065 an unscoped request is also refused on the
        far side, so this is the first of two locks rather than the only one."""
        assert list_tenant_scope(_request(company_id="")) is None

    def test_no_active_company_fails_closed_for_admins_too(self) -> None:
        """No privileged escape hatch: the one thing that produced a
        cross-tenant list was exactly such an exception."""
        assert list_tenant_scope(_request(role="admin", company_id="")) is None

    def test_missing_state_attributes_fail_closed(self) -> None:
        """A request that never passed AuthMiddleware must not read as admin
        with no filter."""
        req = MagicMock()
        del req.state.user_role
        del req.state.company_id
        assert list_tenant_scope(req) is None


class TestMayListAcrossCompanies:
    """Who may ask for a cross-tenant listing."""

    def test_platform_admin_may(self) -> None:
        assert may_list_across_companies(_request(role="admin")) is True

    def test_a_regular_user_may_not(self) -> None:
        assert may_list_across_companies(_request(role="user")) is False

    def test_missing_role_reads_as_non_admin(self) -> None:
        req = MagicMock()
        del req.state.user_role
        assert may_list_across_companies(req) is False
