"""Tests for /projects/{id}/repositories REST endpoints (M1.4, ADR-046)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import Repository as ProtoRepository
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.projects import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@pytest.fixture(autouse=True)
def _visible_all(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=True, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


@dataclass
class _ProtoTs:
    seconds: int = 0


def _ProtoRepo(**over: Any) -> ProtoRepository:  # noqa: N802 — reads as the type it makes
    """A repository exactly as state-service produces it.

    This used to be a hand-written dataclass listing the fields the gateway was
    known to read, and migration 063 broke all five tests that used it: the mapper
    started reading `poll_consecutive_failures`, which the double did not have.
    That is the cheap version of this defect. The expensive one points the other
    way — a double carrying a field the real message does NOT have, which no test
    can fail on, and which is why this project has a MUST about it.

    Built from the real message, so a field added to the proto arrives here for
    free and a field REMOVED from it breaks the test that depends on it.
    """
    defaults: dict[str, Any] = {
        "id": "r-1",
        "project_id": "p-1",
        "name": "airflow",
        "provider": "gitlab",
        "canonical_url": "https://gl.example.com/org/airflow.git",
        "provider_repo_id": "42",
        "default_branch": "main",
    }
    return ProtoRepository(**{**defaults, **over})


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
    owner_id: str = "u-1"
    last_polled_sha: str = ""
    current_branch: str = ""
    last_batch_sha: str = ""
    last_batch_at: _ProtoTs = field(default_factory=_ProtoTs)
    settings_json: str = ""
    company_id: str = "co-test"
    repositories: list[ProtoRepository] = field(default_factory=list)


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


@dataclass
class _RepoResp:
    repository: ProtoRepository = field(default_factory=_ProtoRepo)


@dataclass
class _ListReposResp:
    repositories: list[ProtoRepository] = field(default_factory=list)


@dataclass
class _RemoveResp:
    removed: bool = True


def _make_app(
    *,
    user_id: str = "u-1",
    user_role: str = "user",
    project: _ProtoProject | None = None,
    add_return: _RepoResp | None = None,
    add_exc: BaseException | None = None,
    list_repos: list[ProtoRepository] | None = None,
    update_return: _RepoResp | None = None,
    update_exc: BaseException | None = None,
    remove_return: _RemoveResp | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    mock_state = AsyncMock()
    mock_state.get_project = AsyncMock(
        return_value=_GetProjectResp(project=project or _ProtoProject()),
    )
    mock_state.add_repository = AsyncMock(
        return_value=add_return or _RepoResp(), side_effect=add_exc,
    )
    mock_state.list_repositories = AsyncMock(
        return_value=_ListReposResp(repositories=list_repos or []),
    )
    mock_state.update_repository = AsyncMock(
        return_value=update_return or _RepoResp(), side_effect=update_exc,
    )
    mock_state.remove_repository = AsyncMock(
        return_value=remove_return or _RemoveResp(),
    )
    pool.state = mock_state
    pool.orchestrator = AsyncMock()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        request.state.user_role = user_role
        request.state.company_id = "co-test"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _call(app: FastAPI, method: str, url: str, **kwargs: Any) -> Any:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, url, **kwargs)


_FORGE_BODY = {
    "provider": "gitlab",
    "canonical_url": "https://gl.example.com/org/airflow.git",
    "provider_repo_id": "42",
}


@pytest.mark.asyncio
class TestAddRepository:
    async def test_created_forwards_spec_and_triggers_analysis(self) -> None:
        app, pool = _make_app()
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/repositories", json=_FORGE_BODY,
        )
        assert resp.status_code == 201
        assert resp.json()["name"] == "airflow"
        sent = pool.state.add_repository.await_args.args[0]
        assert sent.project_id == "p-1"
        assert sent.spec.canonical_url == _FORGE_BODY["canonical_url"]
        pool.orchestrator.start_analysis.assert_awaited_once()

    async def test_duplicate_url_maps_409(self) -> None:
        app, _ = _make_app(
            add_exc=GRPCError(GRPCStatus.ALREADY_EXISTS, "taken"),
        )
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/repositories", json=_FORGE_BODY,
        )
        assert resp.status_code == 409

    async def test_non_owner_forbidden(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Opt out of the module's Company-Manager default: a manager legitimately
        # passes the project-config gate, so the deny case needs a plain member.
        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=False, grants=(), access_enabled=True,
            )

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, pool = _make_app(user_id="intruder")
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/repositories", json=_FORGE_BODY,
        )
        assert resp.status_code == 403
        pool.state.add_repository.assert_not_awaited()

    async def test_admin_bypasses_ownership(self) -> None:
        app, _ = _make_app(user_id="not-owner", user_role="admin")
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/repositories", json=_FORGE_BODY,
        )
        assert resp.status_code == 201

    async def test_analysis_failure_does_not_fail_add(self) -> None:
        app, pool = _make_app()
        pool.orchestrator.start_analysis.side_effect = RuntimeError("down")
        resp = await _call(
            app, "POST", "/api/v1/projects/p-1/repositories", json=_FORGE_BODY,
        )
        assert resp.status_code == 201


@pytest.mark.asyncio
class TestListRepositories:
    async def test_lists_and_converts(self) -> None:
        app, _ = _make_app(list_repos=[_ProtoRepo(), _ProtoRepo(id="r-2", name="web")])
        resp = await _call(app, "GET", "/api/v1/projects/p-1/repositories")
        assert resp.status_code == 200
        assert [r["name"] for r in resp.json()["repositories"]] == ["airflow", "web"]


@pytest.mark.asyncio
class TestUpdateRepository:
    async def test_cross_project_repo_hidden_as_404(self) -> None:
        app, _ = _make_app(
            update_return=_RepoResp(repository=_ProtoRepo(project_id="OTHER")),
        )
        resp = await _call(
            app, "PATCH", "/api/v1/projects/p-1/repositories/r-1",
            json={"description": "x"},
        )
        assert resp.status_code == 404

    async def test_updates_description(self) -> None:
        app, pool = _make_app()
        resp = await _call(
            app, "PATCH", "/api/v1/projects/p-1/repositories/r-1",
            json={"description": "dwh"},
        )
        assert resp.status_code == 200
        sent = pool.state.update_repository.await_args.args[0]
        assert sent.description == "dwh"
        assert sent.default_branch is None


@pytest.mark.asyncio
class TestRemoveRepository:
    async def test_removes_and_triggers_analysis(self) -> None:
        app, pool = _make_app(list_repos=[_ProtoRepo()])
        resp = await _call(app, "DELETE", "/api/v1/projects/p-1/repositories/r-1")
        assert resp.status_code == 204
        pool.orchestrator.start_analysis.assert_awaited_once()

    async def test_foreign_repo_id_404_without_delete(self) -> None:
        app, pool = _make_app(list_repos=[_ProtoRepo(id="r-other")])
        resp = await _call(app, "DELETE", "/api/v1/projects/p-1/repositories/r-1")
        assert resp.status_code == 404
        pool.state.remove_repository.assert_not_awaited()
