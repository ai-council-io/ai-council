"""Tests for the authorization dependency factories (ADR-041, phase 3.1)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway import dependencies as dep
from fastapi import HTTPException
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


def _req(
    *,
    role: str = "user",
    user_id: str = "u",
    company: str = "c",
    grpc_pool: MagicMock | None = None,
    path_params: dict[str, str] | None = None,
) -> MagicMock:
    req = MagicMock()
    req.state.user_role = role
    req.state.user_id = user_id
    req.state.company_id = company
    req.app.state.grpc_pool = grpc_pool if grpc_pool is not None else MagicMock()
    req.path_params = path_params if path_params is not None else {}
    return req


def _project_pool(
    *,
    company_id: str = "c",
    owner_id: str = "owner",
    exc: BaseException | None = None,
) -> MagicMock:
    pool = MagicMock()
    pool.state = MagicMock()
    if exc is not None:
        pool.state.get_project = AsyncMock(side_effect=exc)
    else:
        project = MagicMock(id="p1", company_id=company_id, owner_id=owner_id)
        pool.state.get_project = AsyncMock(return_value=MagicMock(project=project))
    return pool


class TestRequirePlatformAdmin:
    def test_admin_ok(self) -> None:
        dep.require_platform_admin(_req(role="admin"))  # no raise

    def test_non_admin_403(self) -> None:
        with pytest.raises(HTTPException) as exc:
            dep.require_platform_admin(_req(role="user"))
        assert exc.value.status_code == 403


@pytest.mark.asyncio
class TestRequirePermission:
    async def test_allow(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dep.permission_cache, "check", AsyncMock(return_value=True))
        await dep.require_permission("settings", "user_management", "view")(_req())

    async def test_deny_403(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dep.permission_cache, "check", AsyncMock(return_value=False))
        with pytest.raises(HTTPException) as exc:
            await dep.require_permission("settings", "user_management", "view")(_req())
        assert exc.value.status_code == 403


@pytest.mark.asyncio
class TestRequireProjectPermission:
    async def test_allow(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dep.permission_cache, "check", AsyncMock(return_value=True))
        pool = _project_pool(company_id="c")
        await dep.require_project_permission("knowledge", "view")(
            _req(company="c", grpc_pool=pool, path_params={"project_id": "p1"}),
        )

    async def test_in_company_deny_403(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dep.permission_cache, "check", AsyncMock(return_value=False))
        pool = _project_pool(company_id="c")
        with pytest.raises(HTTPException) as exc:
            await dep.require_project_permission("knowledge", "view")(
                _req(company="c", grpc_pool=pool, path_params={"project_id": "p1"}),
            )
        assert exc.value.status_code == 403

    async def test_cross_company_hidden_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        check = AsyncMock(return_value=True)
        monkeypatch.setattr(dep.permission_cache, "check", check)
        pool = _project_pool(company_id="other")
        with pytest.raises(HTTPException) as exc:
            await dep.require_project_permission("knowledge", "view")(
                _req(company="c", grpc_pool=pool, path_params={"project_id": "p1"}),
            )
        assert exc.value.status_code == 404
        check.assert_not_awaited()  # existence hidden before any permission check

    async def test_not_found_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dep.permission_cache, "check", AsyncMock(return_value=True))
        pool = _project_pool(exc=GRPCError(GRPCStatus.NOT_FOUND))
        with pytest.raises(HTTPException) as exc:
            await dep.require_project_permission("knowledge", "view")(
                _req(grpc_pool=pool, path_params={"project_id": "p1"}),
            )
        assert exc.value.status_code == 404

    async def test_missing_project_id_400(self) -> None:
        with pytest.raises(HTTPException) as exc:
            await dep.require_project_permission("knowledge", "view")(_req(path_params={}))
        assert exc.value.status_code == 400

    async def test_owner_bypass_passes_is_owner(self, monkeypatch: pytest.MonkeyPatch) -> None:
        check = AsyncMock(return_value=True)
        monkeypatch.setattr(dep.permission_cache, "check", check)
        pool = _project_pool(company_id="c", owner_id="u")  # caller u owns it
        await dep.require_project_permission("knowledge", "edit")(
            _req(user_id="u", company="c", grpc_pool=pool, path_params={"project_id": "p1"}),
        )
        assert check.await_args is not None
        assert check.await_args.kwargs["is_owner"] is True

    async def test_admin_sees_cross_company(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dep.permission_cache, "check", AsyncMock(return_value=True))
        pool = _project_pool(company_id="other")
        await dep.require_project_permission("knowledge", "view")(
            _req(role="admin", company="c", grpc_pool=pool, path_params={"project_id": "p1"}),
        )  # platform admin → not hidden, allowed
