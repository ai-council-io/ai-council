"""Tests for ``POST /api/v1/projects/{id}/move`` — move a project between
companies (ADR-041).

The gateway orchestrates a cross-tenant relabel: it authorizes (admin, or a
Company Manager of BOTH source and target), ensures the resulting owner is an
active member of the target company (adding them when asked), flips the company
in state-service, then drops the source company's project-scoped roles. Only the
gRPC pool is mocked; the full route logic runs.
"""
from __future__ import annotations

import dataclasses
import functools
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.authz.v1 import CompanyMember, ListCompanyMembersResponse
from ai_council_proto.ai_council.state.v1 import (
    GetProjectResponse,
    MoveProjectToCompanyResponse,
    Project,
)
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.projects import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

#: The REAL messages the router consumes. These were hand-written dataclasses "shape-compatible with
#: the betterproto messages"; the ``Project`` one listed only the fields its author knew of, so when
#: the gateway's one projection began reading every field it failed on the first read (the mechanism
#: working — ``knowledge/decision/46b6b5c86586432abd19d99a257a8670``). A real message cannot fall
#: behind the proto.
_ProtoProject = functools.partial(
    Project, id="p-1", name="demo", owner_id="owner-1", company_id="src-co",
)
_GetProjectResp = GetProjectResponse
_MoveResp = MoveProjectToCompanyResponse
_MembersResp = ListCompanyMembersResponse
#: authz-service stores a live membership as ``status='active'`` (``authz_service.repository``),
#: which is the value the move route checks.
_Member = functools.partial(CompanyMember, status="active")


# The companies the caller of the app built last manages — read by the permission cache stub.
_MANAGER_OF: list[str] = []


@pytest.fixture(autouse=True)
def _managers_from_manager_of(monkeypatch: pytest.MonkeyPatch) -> None:
    """Who manages which company comes from the gateway's permission cache — the source every
    gate reads (ADR-120). A test declares it with ``manager_of``; the real cache would read a
    truthy ``is_company_manager`` off the MagicMock authz client and call everyone a manager."""

    async def _eff(_pool: object, _uid: str, company_id: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=company_id in _MANAGER_OF, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


def _make_app(
    *,
    project: Project | None = None,
    target_members: list[CompanyMember] | None = None,
    get_company_exc: BaseException | None = None,
    move_exc: BaseException | None = None,
    add_member_exc: BaseException | None = None,
    purge_exc: BaseException | None = None,
    user_id: str | None = "admin-uuid",
    user_role: str | None = "admin",
    manager_of: list[str] | None = None,
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with a mocked grpc_pool + fake auth middleware.

    ``manager_of`` makes a non-admin caller a Company Manager of exactly those company ids
    (drives the auth matrix, through the permission cache stub above).
    """
    _MANAGER_OF[:] = manager_of or []
    app = FastAPI()
    pool = MagicMock()

    proj = project if project is not None else _ProtoProject()
    moved = dataclasses.replace(proj, company_id="tgt-co")

    state = AsyncMock()
    state.get_project = AsyncMock(return_value=_GetProjectResp(project=proj))
    state.move_project_to_company = AsyncMock(
        return_value=_MoveResp(project=moved), side_effect=move_exc,
    )
    pool.state = state

    authz = AsyncMock()
    authz.get_company = AsyncMock(return_value=MagicMock(), side_effect=get_company_exc)
    authz.list_company_members = AsyncMock(
        return_value=_MembersResp(
            members=target_members
            if target_members is not None
            else [_Member(user_id="owner-1")],
        ),
    )
    authz.add_company_member = AsyncMock(
        return_value=MagicMock(), side_effect=add_member_exc,
    )
    authz.purge_project_roles = AsyncMock(
        return_value=MagicMock(), side_effect=purge_exc,
    )
    pool.authz = authz
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            if user_role is not None:
                request.state.user_role = user_role
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _move(client: AsyncClient, **body: object):
    payload = {"target_company_id": "tgt-co", **body}
    return await client.post("/api/v1/projects/p-1/move", json=payload)


@pytest.mark.asyncio
class TestHappyPaths:
    async def test_owner_already_in_target_moves_without_add(self) -> None:
        app, pool = _make_app(target_members=[_Member(user_id="owner-1")])
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 200
        pool.authz.add_company_member.assert_not_awaited()
        sent = pool.state.move_project_to_company.await_args.args[0]
        assert sent.project_id == "p-1"
        assert sent.new_company_id == "tgt-co"
        assert sent.new_owner_id == ""
        # Source-company project roles dropped.
        purge = pool.authz.purge_project_roles.await_args.args[0]
        assert purge.company_id == "src-co"
        assert purge.project_id == "p-1"

    async def test_new_owner_who_is_target_member(self) -> None:
        app, pool = _make_app(target_members=[_Member(user_id="u-2")])
        async with await _client(app) as client:
            resp = await _move(client, new_owner_id="u-2")
        assert resp.status_code == 200
        pool.authz.add_company_member.assert_not_awaited()
        sent = pool.state.move_project_to_company.await_args.args[0]
        assert sent.new_owner_id == "u-2"

    async def test_add_owner_to_target_when_not_member(self) -> None:
        # Owner not in target + add flag → membership created, then move.
        app, pool = _make_app(target_members=[])
        async with await _client(app) as client:
            resp = await _move(client, add_owner_to_target=True)
        assert resp.status_code == 200
        pool.authz.add_company_member.assert_awaited_once()
        added = pool.authz.add_company_member.await_args.args[0]
        assert added.company_id == "tgt-co"
        assert added.user_id == "owner-1"
        pool.state.move_project_to_company.assert_awaited_once()

    async def test_new_owner_not_member_added_to_target(self) -> None:
        app, pool = _make_app(target_members=[])
        async with await _client(app) as client:
            resp = await _move(client, new_owner_id="u-9", add_owner_to_target=True)
        assert resp.status_code == 200
        added = pool.authz.add_company_member.await_args.args[0]
        assert added.user_id == "u-9"


@pytest.mark.asyncio
class TestRejections:
    async def test_owner_not_member_no_add_flag_returns_400(self) -> None:
        app, pool = _make_app(target_members=[])
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 400
        assert "not a member of the target company" in resp.json()["detail"]
        pool.authz.add_company_member.assert_not_awaited()
        pool.state.move_project_to_company.assert_not_awaited()

    async def test_same_company_returns_400(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/move", json={"target_company_id": "src-co"},
            )
        assert resp.status_code == 400
        pool.state.move_project_to_company.assert_not_awaited()

    async def test_missing_target_company_id_returns_422(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/move", json={})
        assert resp.status_code == 422

    async def test_project_not_found_returns_404(self) -> None:
        app, _ = _make_app()
        app.state.grpc_pool.state.get_project = AsyncMock(
            side_effect=GRPCError(GRPCStatus.NOT_FOUND, "gone"),
        )
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 404

    async def test_target_company_not_found_returns_404(self) -> None:
        app, pool = _make_app(
            get_company_exc=GRPCError(GRPCStatus.NOT_FOUND, "no company"),
        )
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 404
        pool.state.move_project_to_company.assert_not_awaited()


@pytest.mark.asyncio
class TestAuthorization:
    async def test_admin_moves_without_membership_lookup(self) -> None:
        app, pool = _make_app(user_role="admin")
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 200
        # Admin bypass: no membership lookup of any kind.
        pool.authz.list_companies_for_user.assert_not_awaited()
        pool.authz.get_effective_permissions.assert_not_awaited()

    async def test_manager_of_both_allowed(self) -> None:
        app, pool = _make_app(
            user_role="user", manager_of=["src-co", "tgt-co"],
        )
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 200
        pool.state.move_project_to_company.assert_awaited_once()

    async def test_manager_of_source_only_denied(self) -> None:
        app, pool = _make_app(user_role="user", manager_of=["src-co"])
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 403
        pool.state.move_project_to_company.assert_not_awaited()

    async def test_manager_of_target_only_denied(self) -> None:
        app, pool = _make_app(user_role="user", manager_of=["tgt-co"])
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 403
        pool.state.move_project_to_company.assert_not_awaited()

    async def test_plain_member_denied(self) -> None:
        app, pool = _make_app(user_role="user", manager_of=[])
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 403
        pool.state.move_project_to_company.assert_not_awaited()


@pytest.mark.asyncio
class TestResilience:
    async def test_purge_failure_does_not_fail_move(self) -> None:
        # The move already committed; a purge blip must not 500 the request.
        app, pool = _make_app(purge_exc=GRPCError(GRPCStatus.UNAVAILABLE, "down"))
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 200
        pool.state.move_project_to_company.assert_awaited_once()

    async def test_move_invalid_argument_returns_400(self) -> None:
        app, _ = _make_app(
            move_exc=GRPCError(GRPCStatus.INVALID_ARGUMENT, "bad"),
        )
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 400

    async def test_move_channel_error_returns_503(self) -> None:
        app, _ = _make_app(move_exc=RuntimeError("no channel"))
        async with await _client(app) as client:
            resp = await _move(client)
        assert resp.status_code == 503
