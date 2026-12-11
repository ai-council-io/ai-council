"""Unit tests for gateway company-context resolution (ADR-041, phase 1.5.a).

The active company decides what every company-scoped read returns, so *how* it
is chosen is part of the contract, not an implementation detail. Two properties
these tests pin down:

  * a stored preference wins, so a user's own choice survives token refresh and
    re-login (before this, ``switch_company`` lasted one access-token TTL);
  * with no usable preference the fallback is **stable** — it does not change
    because some other company was created. It used to inherit
    ``company_ids[0]`` from the authz repository's ``created_at DESC`` ordering,
    an ordering chosen for the header switcher's UI. A list-ordering decision
    silently decided authorization scope, so creating a company (or being added
    to one by a test run) relocated existing users on their next login.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from api_gateway.config import settings
from api_gateway.routes.auth import _extract_active_company, _resolve_active_company
from grpclib import GRPCError

DEFAULT = settings.default_company_id


def _view(
    company_id: str,
    *,
    created_at: int = 0,
    status: str = "active",
    member_status: str = "active",
) -> MagicMock:
    """A membership view as authz returns it.

    ``created_at`` is a betterproto Timestamp; only ``.seconds`` is read.
    """
    return MagicMock(
        company=MagicMock(
            id=company_id, status=status, created_at=MagicMock(seconds=created_at),
        ),
        member_status=member_status,
    )


def _pool(memberships: list[MagicMock], *, company: MagicMock | None = None) -> MagicMock:
    pool = MagicMock()
    pool.authz.list_companies_for_user = AsyncMock(
        return_value=MagicMock(memberships=memberships),
    )
    pool.authz.add_company_member = AsyncMock(return_value=MagicMock())
    pool.authz.get_company = AsyncMock(
        return_value=MagicMock(company=company if company is not None else MagicMock(id="")),
    )
    return pool


@pytest.mark.asyncio
class TestResolveActiveCompany:
    async def test_no_membership_auto_enrolls_default(self) -> None:
        pool = _pool([])
        result = await _resolve_active_company(pool, "u-1", "user")
        assert result == DEFAULT
        pool.authz.add_company_member.assert_awaited_once()
        req = pool.authz.add_company_member.await_args.args[0]
        assert req.company_id == DEFAULT
        assert req.user_id == "u-1"
        assert req.is_company_manager is False

    async def test_admin_auto_enroll_is_manager(self) -> None:
        pool = _pool([])
        await _resolve_active_company(pool, "admin-1", "admin")
        req = pool.authz.add_company_member.await_args.args[0]
        assert req.is_company_manager is True

    async def test_preferred_membership_honored(self) -> None:
        pool = _pool([_view("c-9", created_at=200), _view("c-2", created_at=100)])
        result = await _resolve_active_company(pool, "u-1", "user", preferred="c-2")
        assert result == "c-2"
        pool.authz.add_company_member.assert_not_awaited()

    async def test_preferred_not_member_falls_back(self) -> None:
        pool = _pool([_view("c-9", created_at=100)])
        result = await _resolve_active_company(pool, "u-1", "user", preferred="c-x")
        assert result == "c-9"

    async def test_authz_down_fail_soft_to_default(self) -> None:
        pool = MagicMock()
        pool.authz.list_companies_for_user = AsyncMock(
            side_effect=GRPCError(grpclib.const.Status.UNAVAILABLE),
        )
        result = await _resolve_active_company(pool, "u-1", "user")
        assert result == DEFAULT


@pytest.mark.asyncio
class TestFallbackIsStable:
    """The regression this whole change exists for."""

    async def test_falls_back_to_the_oldest_membership(self) -> None:
        """Not "first in the list" — the list is ordered newest-first for the UI."""
        pool = _pool([
            _view("c-new", created_at=300),
            _view("c-mid", created_at=200),
            _view("c-old", created_at=100),
        ])
        assert await _resolve_active_company(pool, "u-1", "user") == "c-old"

    async def test_a_newly_created_company_does_not_relocate_the_user(self) -> None:
        """Measured 2026-07-28: the admin's VMs lived in the oldest company while
        login kept landing them in the newest, so the workspace showed no VMs."""
        before = _pool([_view("home", created_at=100)])
        assert await _resolve_active_company(before, "u-1", "user") == "home"
        # Someone creates a company and adds the user — a QA run is enough.
        after = _pool([_view("brand-new", created_at=999), _view("home", created_at=100)])
        assert await _resolve_active_company(after, "u-1", "user") == "home"

    async def test_equal_timestamps_break_ties_deterministically(self) -> None:
        """Two companies created in the same second must not make the landing
        company depend on row order."""
        a = _pool([_view("bbb", created_at=100), _view("aaa", created_at=100)])
        b = _pool([_view("aaa", created_at=100), _view("bbb", created_at=100)])
        assert await _resolve_active_company(a, "u-1", "user") == "aaa"
        assert await _resolve_active_company(b, "u-1", "user") == "aaa"

    async def test_missing_timestamps_still_resolve(self) -> None:
        """A company row with no created_at must not crash login; it sorts as
        oldest and the id tiebreak keeps the choice deterministic."""
        pool = _pool([_view("zzz", created_at=500), _view("aaa", created_at=0)])
        assert await _resolve_active_company(pool, "u-1", "user") == "aaa"


@pytest.mark.asyncio
class TestUnusableCompaniesAreNeverTheLandingScope:
    """Landing in a suspended tenant means every scoped read fails after login,
    which reads as "my data is gone" rather than "this tenant is frozen"."""

    async def test_suspended_company_is_skipped_in_fallback(self) -> None:
        pool = _pool([
            _view("frozen", created_at=100, status="suspended"),
            _view("live", created_at=200),
        ])
        assert await _resolve_active_company(pool, "u-1", "user") == "live"

    async def test_suspended_membership_is_skipped_in_fallback(self) -> None:
        pool = _pool([
            _view("benched", created_at=100, member_status="suspended"),
            _view("live", created_at=200),
        ])
        assert await _resolve_active_company(pool, "u-1", "user") == "live"

    async def test_suspended_preference_is_not_honored(self) -> None:
        pool = _pool([
            _view("frozen", created_at=100, status="suspended"),
            _view("live", created_at=200),
        ])
        result = await _resolve_active_company(pool, "u-1", "user", preferred="frozen")
        assert result == "live"

    async def test_all_memberships_unusable_falls_back_to_default(self) -> None:
        """Never return a company we just judged unusable."""
        pool = _pool([_view("frozen", created_at=100, status="suspended")])
        assert await _resolve_active_company(pool, "u-1", "user") == DEFAULT
        # Auto-enrol is for users with NO memberships; this user has one.
        pool.authz.add_company_member.assert_not_awaited()


@pytest.mark.asyncio
class TestPlatformAdminPreference:
    """A platform admin may switch into a company they are not a member of. If
    resolve demanded membership, the next token refresh would evict them from
    the tenant they are inspecting, mid-session."""

    async def test_admin_keeps_a_non_member_company_that_exists(self) -> None:
        pool = _pool(
            [_view("own", created_at=100)],
            company=MagicMock(id="other", status="active"),
        )
        result = await _resolve_active_company(pool, "admin-1", "admin", preferred="other")
        assert result == "other"
        # The lookup asks for the right company. Stubs accept any field name, so
        # without this the request shape rests entirely on the type checker.
        req = pool.authz.get_company.await_args.args[0]
        assert req.id == "other"

    async def test_admin_non_member_preference_must_be_an_active_company(self) -> None:
        pool = _pool(
            [_view("own", created_at=100)],
            company=MagicMock(id="gone", status="deleted"),
        )
        result = await _resolve_active_company(pool, "admin-1", "admin", preferred="gone")
        assert result == "own"

    async def test_admin_unknown_company_falls_back(self) -> None:
        pool = _pool([_view("own", created_at=100)], company=MagicMock(id=""))
        result = await _resolve_active_company(pool, "admin-1", "admin", preferred="ghost")
        assert result == "own"

    async def test_lookup_failure_does_not_break_login(self) -> None:
        pool = _pool([_view("own", created_at=100)])
        pool.authz.get_company = AsyncMock(
            side_effect=GRPCError(grpclib.const.Status.UNAVAILABLE),
        )
        result = await _resolve_active_company(pool, "admin-1", "admin", preferred="other")
        assert result == "own"

    async def test_non_admin_never_gets_a_non_member_company(self) -> None:
        pool = _pool(
            [_view("own", created_at=100)],
            company=MagicMock(id="other", status="active"),
        )
        result = await _resolve_active_company(pool, "u-1", "user", preferred="other")
        assert result == "own"
        pool.authz.get_company.assert_not_awaited()


class TestExtractActiveCompany:
    """Reads the persisted preference out of the user's settings blob. It shares
    that blob with draft_mode, so it must tolerate anything stored there."""

    def test_reads_the_stored_company(self) -> None:
        assert _extract_active_company('{"active_company_id": "c-7"}') == "c-7"

    def test_absent_key_is_empty(self) -> None:
        assert _extract_active_company('{"draft_mode": true}') == ""

    def test_empty_settings_is_empty(self) -> None:
        assert _extract_active_company("") == ""

    def test_malformed_json_is_empty(self) -> None:
        assert _extract_active_company("{not json") == ""

    def test_non_object_settings_is_empty(self) -> None:
        assert _extract_active_company("[1, 2]") == ""

    def test_non_string_value_is_empty(self) -> None:
        """Never hand a non-string into a JWT claim."""
        assert _extract_active_company('{"active_company_id": 42}') == ""


# ---------------------------------------------------------------------------
# The login route reads the stored preference
# ---------------------------------------------------------------------------


@dataclass
class _LoginUser:
    settings_json: str = "{}"
    id: str = "u-1"
    email: str = "u@x.io"
    name: str = "U"
    role: str = "user"
    is_active: bool = True



@pytest.mark.asyncio
class TestLoginHonoursTheStoredCompany:
    @staticmethod
    def _app(settings_json: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, AsyncMock]:
        import api_gateway.routes.auth as auth_mod
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient

        app = FastAPI()
        pool = MagicMock()
        # A dataclass, not MagicMock: ``name`` is reserved on Mock and would
        # reach the response model as a Mock instead of a string.
        user = _LoginUser(settings_json=settings_json)
        pool.state.authenticate_user = AsyncMock(
            return_value=MagicMock(authenticated=True, user=user),
        )
        app.state.grpc_pool = pool
        app.include_router(auth_mod.router)
        resolve = AsyncMock(return_value="co-1")
        monkeypatch.setattr(auth_mod, "_resolve_active_company", resolve)
        monkeypatch.setattr(auth_mod, "create_refresh_token", AsyncMock(return_value="rt"))
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://t")
        return client, resolve

    async def test_login_prefers_the_stored_company(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, resolve = self._app('{"active_company_id": "chosen-co"}', monkeypatch)
        async with client as c:
            r = await c.post(
                "/api/v1/auth/login", json={"email": "u@x.io", "password": "pw"},
            )
        assert r.status_code == 200
        assert resolve.await_args is not None
        assert resolve.await_args.kwargs["preferred"] == "chosen-co"

    async def test_login_without_a_stored_company_passes_no_preference(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, resolve = self._app("{}", monkeypatch)
        async with client as c:
            r = await c.post(
                "/api/v1/auth/login", json={"email": "u@x.io", "password": "pw"},
            )
        assert r.status_code == 200
        assert resolve.await_args is not None
        assert resolve.await_args.kwargs["preferred"] == ""
