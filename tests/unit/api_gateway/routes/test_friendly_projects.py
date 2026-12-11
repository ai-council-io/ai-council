"""Tests for /projects/{id}/friends REST endpoints (symmetric peer links)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.dependencies import PROJECT_FEATURE
from api_gateway.routes.projects import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

OWNER = "u-1"


@dataclass
class _ProtoTs:
    seconds: int = 0


@dataclass
class _ProtoProject:
    id: str = "p-1"
    name: str = "Proj"
    path: str = ""
    languages: list[str] = field(default_factory=list)
    canonical_url: str = ""
    provider: str = "local"
    provider_project_id: str = ""
    default_branch: str = ""
    owner_id: str = OWNER
    last_polled_sha: str = ""
    current_branch: str = ""
    last_batch_sha: str = ""
    last_batch_at: _ProtoTs = field(default_factory=_ProtoTs)
    settings_json: str = ""
    company_id: str = "co-test"
    repositories: list[Any] = field(default_factory=list)


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


@dataclass
class _ListFriendsResp:
    projects: list[_ProtoProject] = field(default_factory=list)


@dataclass
class _RemoveResp:
    removed: bool = True


def _make_app(
    *,
    user_id: str = OWNER,
    user_role: str = "user",
    projects: dict[str, _ProtoProject] | None = None,
    friends: list[_ProtoProject] | None = None,
    add_exc: BaseException | None = None,
    remove_return: _RemoveResp | None = None,
) -> tuple[FastAPI, MagicMock]:
    """Wire a router-only app whose state-service calls are mocked."""
    known = projects or {"p-1": _ProtoProject(), "p-2": _ProtoProject(id="p-2", name="Peer")}

    app = FastAPI()
    pool = MagicMock()
    mock_state = AsyncMock()

    async def _get_project(req: Any) -> _GetProjectResp:
        project = known.get(req.id)
        if project is None:
            raise GRPCError(GRPCStatus.NOT_FOUND, "no such project")
        return _GetProjectResp(project=project)

    mock_state.get_project = AsyncMock(side_effect=_get_project)
    mock_state.add_friendly_project = AsyncMock(side_effect=add_exc)
    mock_state.remove_friendly_project = AsyncMock(
        return_value=remove_return or _RemoveResp(),
    )
    mock_state.list_friendly_projects = AsyncMock(
        return_value=_ListFriendsResp(projects=friends or []),
    )
    pool.state = mock_state
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        request.state.user_role = user_role
        request.state.company_id = "co-test"
        return await call_next(request)

    app.include_router(router)
    return app, pool


def _plain_member(monkeypatch: pytest.MonkeyPatch) -> None:
    """Caller is an ordinary member with no grants — the config-gate deny baseline.

    Linking projects is gated on ``project_feature:settings:edit`` (or
    ownership) per project. A Company Manager legitimately passes that gate, so
    an ownership test must NOT use ``_grant_all`` or it proves nothing.
    """

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=False, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


def _grant_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """Caller is a Company Manager — every project in the company is visible."""

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=True, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


def _grant_projects(monkeypatch: pytest.MonkeyPatch, *project_ids: str) -> None:
    """Caller is a plain member with a read grant on exactly ``project_ids``."""
    grants = tuple(
        Grant(
            resource_type=PROJECT_FEATURE,
            scope_id=pid,
            feature="project",
            action="read",
            effect=1,
        )
        for pid in project_ids
    )

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=False, grants=grants, access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


async def _call(app: FastAPI, method: str, url: str, **kwargs: Any) -> Any:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, url, **kwargs)


@pytest.mark.asyncio
class TestListFriendlyProjects:
    async def test_lists_friends(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _grant_all(monkeypatch)
        app, pool = _make_app(friends=[_ProtoProject(id="p-2", name="Peer")])
        resp = await _call(app, "GET", "/api/v1/projects/p-1/friends")
        assert resp.status_code == 200
        assert resp.json() == {"friends": [{"id": "p-2", "name": "Peer"}]}
        assert pool.state.list_friendly_projects.await_args.args[0].project_id == "p-1"

    async def test_invisible_friends_are_filtered_out(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A friend the caller has no grant for must not leak its id or name."""
        _grant_projects(monkeypatch, "p-1", "p-2")
        app, _ = _make_app(
            user_id="stranger",
            friends=[
                _ProtoProject(id="p-2", name="Peer", owner_id="someone"),
                _ProtoProject(id="p-3", name="Secret", owner_id="someone"),
            ],
        )
        resp = await _call(app, "GET", "/api/v1/projects/p-1/friends")
        assert resp.status_code == 200
        assert resp.json() == {"friends": [{"id": "p-2", "name": "Peer"}]}

    async def test_invisible_parent_project_404s(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _grant_projects(monkeypatch)  # no grants at all
        app, pool = _make_app(user_id="stranger")
        resp = await _call(app, "GET", "/api/v1/projects/p-1/friends")
        assert resp.status_code == 404
        pool.state.list_friendly_projects.assert_not_awaited()

    async def test_unknown_project_404s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _grant_all(monkeypatch)
        app, _ = _make_app()
        resp = await _call(app, "GET", "/api/v1/projects/ghost/friends")
        assert resp.status_code == 404


@pytest.mark.asyncio
class TestAddFriendlyProject:
    async def test_owner_of_both_creates_link(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _grant_all(monkeypatch)
        app, pool = _make_app()
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "p-2"},
        )
        assert resp.status_code == 201
        sent = pool.state.add_friendly_project.await_args.args[0]
        assert (sent.project_id, sent.friend_project_id) == ("p-1", "p-2")

    async def test_non_owner_of_parent_forbidden(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _plain_member(monkeypatch)
        app, pool = _make_app(user_id="intruder")
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "p-2"},
        )
        assert resp.status_code == 403
        pool.state.add_friendly_project.assert_not_awaited()

    async def test_owner_of_only_one_project_forbidden(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Owning p-1 must not let you attach someone else's p-2 to it."""
        _plain_member(monkeypatch)
        app, pool = _make_app(
            projects={
                "p-1": _ProtoProject(),
                "p-2": _ProtoProject(id="p-2", owner_id="someone-else"),
            },
        )
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "p-2"},
        )
        assert resp.status_code == 403
        pool.state.add_friendly_project.assert_not_awaited()

    async def test_admin_bypasses_ownership(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _grant_all(monkeypatch)
        app, _ = _make_app(
            user_id="not-owner",
            user_role="admin",
            projects={
                "p-1": _ProtoProject(),
                "p-2": _ProtoProject(id="p-2", owner_id="someone-else"),
            },
        )
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "p-2"},
        )
        assert resp.status_code == 201

    async def test_unknown_friend_404s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _grant_all(monkeypatch)
        app, pool = _make_app()
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "ghost"},
        )
        assert resp.status_code == 404
        pool.state.add_friendly_project.assert_not_awaited()

    async def test_duplicate_maps_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _grant_all(monkeypatch)
        app, _ = _make_app(add_exc=GRPCError(GRPCStatus.ALREADY_EXISTS, "friends"))
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "p-2"},
        )
        assert resp.status_code == 409

    async def test_invalid_argument_maps_400(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _grant_all(monkeypatch)
        app, _ = _make_app(
            add_exc=GRPCError(GRPCStatus.INVALID_ARGUMENT, "different company"),
        )
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/friends",
            json={"friend_project_id": "p-2"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "different company"


@pytest.mark.asyncio
class TestRemoveFriendlyProject:
    async def test_owner_of_both_removes_link(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _grant_all(monkeypatch)
        app, pool = _make_app()
        resp = await _call(app, "DELETE", "/api/v1/projects/p-1/friends/p-2")
        assert resp.status_code == 204
        sent = pool.state.remove_friendly_project.await_args.args[0]
        assert (sent.project_id, sent.friend_project_id) == ("p-1", "p-2")

    async def test_non_owner_forbidden(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _plain_member(monkeypatch)
        app, pool = _make_app(user_id="intruder")
        resp = await _call(app, "DELETE", "/api/v1/projects/p-1/friends/p-2")
        assert resp.status_code == 403
        pool.state.remove_friendly_project.assert_not_awaited()

    async def test_owner_of_only_one_project_forbidden(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _plain_member(monkeypatch)
        app, pool = _make_app(
            projects={
                "p-1": _ProtoProject(),
                "p-2": _ProtoProject(id="p-2", owner_id="someone-else"),
            },
        )
        resp = await _call(app, "DELETE", "/api/v1/projects/p-1/friends/p-2")
        assert resp.status_code == 403
        pool.state.remove_friendly_project.assert_not_awaited()

    async def test_non_friends_404s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _grant_all(monkeypatch)
        app, _ = _make_app(remove_return=_RemoveResp(removed=False))
        resp = await _call(app, "DELETE", "/api/v1/projects/p-1/friends/p-2")
        assert resp.status_code == 404
