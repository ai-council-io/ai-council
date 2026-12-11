"""Tests for projects REST endpoints — forge-origin create path (T1.7.c, ADR-024/ADR-025).

The api-gateway ``/projects`` surface is thin-proxy: pydantic → ProtoCreateProject →
state-service gRPC. These tests pin the translation of the new forge-identity fields
(``canonical_url`` / ``provider`` / ``provider_project_id`` / ``default_branch``) added
in T2.1 and consumed by T1.7.c's ``NewProjectFromForgeDialog`` wiring.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse, Timestamp
from ai_council_proto.ai_council.orchestrator.v1 import PurgeProjectResponse
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectResponse,
    GetProjectResponse,
    ListProjectsResponse,
    Project,
)
from ai_council_shared.authz_resolution import Grant
from ai_council_shared.tenant_scope import TenantScope
from api_gateway.authz_cache import (
    EffectivePermissions,
    permission_cache,
)
from api_gateway.extension import GatewayExtension
from api_gateway.routes.projects import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions


@pytest.fixture(autouse=True)
def _module_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two things this module's non-authz tests need, and nothing more.

    ``POST /projects`` is gated on a ``project_create`` grant (ADR-041 phase 3.4.b),
    and list/get gate visibility on the effective set (phase 6.2) — a Company
    Manager sees every project in the company. Both are granted here so the
    translation/passthrough tests are not fighting authz.

    Every OTHER permission question falls through to the real lattice, so a
    gate added to a route in this module cannot ride on this fixture. The
    source-gating tests re-patch ``check`` with a recorder; the config-gate
    tests opt out via ``_plain_member``.
    """
    stub_permissions(
        monkeypatch,
        allow=[("project_create", "disk"), ("project_create", "forge")],
        is_company_manager=True,
    )


def _patch_effective(
    monkeypatch: pytest.MonkeyPatch,
    *,
    is_company_manager: bool = False,
    grants: tuple[Grant, ...] = (),
    access_enabled: bool = True,
) -> None:
    """Override the cached effective set for a single visibility test."""

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=is_company_manager,
            grants=grants,
            access_enabled=access_enabled,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)

#: The REAL messages the router consumes. These were hand-written dataclasses "shape-compatible with
#: the betterproto messages"; the ``Project`` one listed only the fields its author knew of, so when
#: the gateway's one projection began reading every field it failed on the first read (the mechanism
#: working — ``knowledge/decision/46b6b5c86586432abd19d99a257a8670``). A real message cannot fall
#: behind the proto.
_ProtoProject = Project
_ProtoTs = Timestamp
_PaginationResp = PaginatedResponse
_CreateProjectResp = CreateProjectResponse
_ListProjectsResp = ListProjectsResponse
_GetProjectResp = GetProjectResponse


def _make_app(
    *,
    create_return: _CreateProjectResp | None = None,
    list_return: _ListProjectsResp | None = None,
    get_return: _GetProjectResp | None = None,
    get_project_exc: BaseException | None = None,
    create_exc: BaseException | None = None,
    user_id: str | None = None,
    user_role: str = "user",
    company_id: str = "co-test",
    update_settings_return: _GetProjectResp | None = None,
    update_settings_exc: BaseException | None = None,
    forge_link_return: _GetProjectResp | None = None,
    forge_link_exc: BaseException | None = None,
    memberships: tuple[str, ...] = (),
    purge_exc: BaseException | None = None,
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with a mocked grpc_pool.state client.

    If ``user_id`` is provided the fake ``AuthMiddleware`` stamps it onto
    ``request.state.user_id`` — exercises the T1.8.a owner_id passthrough
    path in ``create_project``. Without it (the default) the endpoint falls
    back to the "unauthenticated" branch (``owner_id=""``), which matches
    the legacy no-middleware tests that predate T1.8.a.
    """
    app = FastAPI()

    pool = MagicMock()
    mock_state = AsyncMock()
    mock_state.create_project = AsyncMock(
        return_value=create_return or _CreateProjectResp(),
        side_effect=create_exc,
    )
    mock_state.list_projects = AsyncMock(
        return_value=list_return or _ListProjectsResp(pagination=_PaginationResp()),
    )
    mock_state.get_project = AsyncMock(
        return_value=get_return or _GetProjectResp(),
        side_effect=get_project_exc,
    )
    mock_state.update_project_settings = AsyncMock(
        return_value=update_settings_return or _GetProjectResp(),
        side_effect=update_settings_exc,
    )
    mock_state.update_project_forge_identity = AsyncMock(
        return_value=forge_link_return or _GetProjectResp(),
        side_effect=forge_link_exc,
    )
    pool.state = mock_state
    # ADR-041: a cross-company listing asks authz which companies the caller
    # belongs to. Shape-compatible stand-in for CompanyMembershipView.
    pool.authz = AsyncMock()
    pool.authz.list_companies_for_user = AsyncMock(
        return_value=SimpleNamespace(
            memberships=[
                SimpleNamespace(company=SimpleNamespace(id=cid))
                for cid in memberships
            ],
        ),
    )
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    pool.graph = AsyncMock()
    pool.vector = AsyncMock()
    # ADR-180: clearing and deleting are the orchestrator's; the route marks and hands over.
    pool.orchestrator = AsyncMock()
    pool.orchestrator.purge_project = AsyncMock(
        return_value=PurgeProjectResponse(workflow_id="project-purge-clear-p-1", started=True),
        side_effect=purge_exc,
    )
    app.state.grpc_pool = pool
    app.state.extension = GatewayExtension()

    if user_id is not None:
        from fastapi import Request

        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            # Mirror AuthMiddleware: an authenticated request carries a user_id,
            # role and active company (ADR-041). ``company_id`` defaults to a
            # tenant so the tenant-filtered ``GET /projects`` is not fail-closed.
            request.state.user_id = user_id
            request.state.user_role = user_role
            request.state.company_id = company_id
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestCreateProject:
    async def test_forge_origin_forwards_all_identity_fields(self) -> None:
        """GitHub project: every forge field lands in the ProtoCreateProject."""
        app, pool = _make_app(
            user_id="creator-1",
            create_return=_CreateProjectResp(
                project=_ProtoProject(
                    id="p-1",
                    name="acme/alpha",
                    path="https://github.com/acme/alpha",
                    languages=["python"],
                    canonical_url="https://github.com/acme/alpha",
                    provider="github",
                    provider_project_id="acme/alpha",
                    default_branch="main",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={
                    "name": "acme/alpha",
                    "repository_url": "https://github.com/acme/alpha",
                    "canonical_url": "https://github.com/acme/alpha",
                    "provider": "github",
                    "provider_project_id": "acme/alpha",
                    "default_branch": "main",
                },
            )

        assert resp.status_code == 201
        body = resp.json()
        assert body["canonical_url"] == "https://github.com/acme/alpha"
        assert body["provider"] == "github"
        assert body["provider_project_id"] == "acme/alpha"
        assert body["default_branch"] == "main"

        # The proxied gRPC call carries every field — the servicer is then
        # responsible for treating empty strings as "not set" (T2.1).
        call = pool.state.create_project.await_args.args[0]
        assert call.name == "acme/alpha"
        assert call.path == "https://github.com/acme/alpha"
        assert call.canonical_url == "https://github.com/acme/alpha"
        assert call.provider == "github"
        assert call.provider_project_id == "acme/alpha"
        assert call.default_branch == "main"

    async def test_legacy_request_omits_forge_fields_on_wire(self) -> None:
        """Legacy payload (path-only) sends empty strings downstream."""
        app, pool = _make_app(
            user_id="creator-1",
            create_return=_CreateProjectResp(
                project=_ProtoProject(
                    id="p-legacy",
                    name="legacy",
                    path="/srv/legacy",
                    canonical_url="local://p-legacy",
                    provider="local",
                    default_branch="main",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={"name": "legacy", "repository_url": "/srv/legacy"},
            )

        assert resp.status_code == 201
        body = resp.json()
        assert body["provider"] == "local"
        assert body["canonical_url"] == "local://p-legacy"

        call = pool.state.create_project.await_args.args[0]
        assert call.canonical_url == ""
        assert call.provider == ""
        assert call.provider_project_id == ""
        # pydantic default is "main" — forwarded verbatim, servicer treats
        # "main" identical to an explicit request.
        assert call.default_branch == "main"

    async def test_rejects_unknown_provider_at_schema_layer(self) -> None:
        """pydantic Literal narrows provider to ('gitlab','github','local')."""
        app, _pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={
                    "name": "bad",
                    "repository_url": "https://example.com",
                    "canonical_url": "https://example.com",
                    "provider": "no-such-forge",  # not a forge, not local
                },
            )
        assert resp.status_code == 422

    async def test_gitlab_origin_forwards_numeric_provider_project_id(self) -> None:
        """GitLab provider_repo_id is numeric — should round-trip verbatim."""
        app, pool = _make_app(
            user_id="creator-1",
            create_return=_CreateProjectResp(
                project=_ProtoProject(
                    id="p-2",
                    name="acme/beta",
                    path="https://gitlab.com/acme/beta",
                    canonical_url="https://gitlab.com/acme/beta",
                    provider="gitlab",
                    provider_project_id="42",
                    default_branch="develop",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={
                    "name": "acme/beta",
                    "repository_url": "https://gitlab.com/acme/beta",
                    "canonical_url": "https://gitlab.com/acme/beta",
                    "provider": "gitlab",
                    "provider_project_id": "42",
                    "default_branch": "develop",
                },
            )
        assert resp.status_code == 201
        assert resp.json()["provider_project_id"] == "42"
        call = pool.state.create_project.await_args.args[0]
        assert call.provider == "gitlab"
        assert call.provider_project_id == "42"
        assert call.default_branch == "develop"


@pytest.mark.asyncio
class TestCreateProjectSeedsConventions:
    """ADR-048: on successful create the gateway seeds default conventions into
    the new project (graph-service RPC), best-effort so it never fails create."""

    async def test_seed_called_with_new_project_id(self) -> None:
        from ai_council_proto.ai_council.graph.v1 import SeedDefaultConventionsRequest

        app, pool = _make_app(
            user_id="creator-1",
            create_return=_CreateProjectResp(
                project=_ProtoProject(id="p-seed", name="fresh", path="/tmp/fresh"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={"name": "fresh", "repository_url": "/tmp/fresh"},
            )
        assert resp.status_code == 201
        pool.graph.seed_default_conventions.assert_awaited_once()
        sent = pool.graph.seed_default_conventions.await_args.args[0]
        assert isinstance(sent, SeedDefaultConventionsRequest)
        assert sent.project_id == "p-seed"

    async def test_seed_failure_does_not_fail_create(self) -> None:
        app, pool = _make_app(
            user_id="creator-1",
            create_return=_CreateProjectResp(
                project=_ProtoProject(id="p-seed", name="fresh", path="/tmp/fresh"),
            ),
        )
        # graph-service unavailable / seeding errors → create must still succeed;
        # graph-service's reconcile pass seeds this project within a minute.
        pool.graph.seed_default_conventions = AsyncMock(
            side_effect=RuntimeError("graph down"),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={"name": "fresh", "repository_url": "/tmp/fresh"},
            )
        assert resp.status_code == 201
        assert resp.json()["id"] == "p-seed"


@pytest.mark.asyncio
class TestListGetProjects:
    async def test_list_surfaces_forge_fields(self) -> None:
        """GET /projects exposes provider + canonical_url so the UI can group."""
        app, _pool = _make_app(
            user_id="lister-1",
            list_return=_ListProjectsResp(
                projects=[
                    _ProtoProject(
                        id="p-1",
                        name="legacy",
                        path="/srv/legacy",
                        canonical_url="local://p-1",
                        provider="local",
                        default_branch="main",
                    ),
                    _ProtoProject(
                        id="p-2",
                        name="acme/beta",
                        path="https://gitlab.com/acme/beta",
                        canonical_url="https://gitlab.com/acme/beta",
                        provider="gitlab",
                        provider_project_id="42",
                        default_branch="develop",
                    ),
                ],
                pagination=_PaginationResp(total=2),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")

        assert resp.status_code == 200
        rows = resp.json()["projects"]
        assert rows[0]["provider"] == "local"
        assert rows[0]["canonical_url"] == "local://p-1"
        assert rows[1]["provider"] == "gitlab"
        assert rows[1]["provider_project_id"] == "42"
        assert rows[1]["default_branch"] == "develop"

    async def test_get_surfaces_forge_fields(self) -> None:
        """GET /projects/{id} exposes forge-identity columns for project detail."""
        app, _pool = _make_app(
            get_return=_GetProjectResp(
                project=_ProtoProject(
                    id="p-42",
                    name="acme/gamma",
                    path="https://github.com/acme/gamma",
                    canonical_url="https://github.com/acme/gamma",
                    provider="github",
                    provider_project_id="acme/gamma",
                    default_branch="main",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-42")

        assert resp.status_code == 200
        body = resp.json()
        assert body["provider"] == "github"
        assert body["provider_project_id"] == "acme/gamma"
        assert body["default_branch"] == "main"
        assert body["canonical_url"] == "https://github.com/acme/gamma"

    async def test_get_surfaces_last_batch_when_set(self) -> None:
        """T11.4 — GET exposes the batch watermark + ISO timestamp so the
        quality page can render "Metrics as of X"."""
        app, _pool = _make_app(
            get_return=_GetProjectResp(
                project=_ProtoProject(
                    id="p-b",
                    name="acme/batched",
                    last_batch_sha="batchsha123",
                    last_batch_at=_ProtoTs(seconds=1_700_000_000),
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-b")

        assert resp.status_code == 200
        body = resp.json()
        assert body["last_batch_sha"] == "batchsha123"
        # Rendered as ISO-8601 (2023-11-14T…), not the raw epoch int.
        assert body["last_batch_at"] is not None
        assert body["last_batch_at"].startswith("2023-11-")

    async def test_get_last_batch_null_when_never_batched(self) -> None:
        """seconds==0 → never batched → both fields surface as null."""
        app, _pool = _make_app(
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-fresh", name="fresh"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-fresh")

        assert resp.status_code == 200
        body = resp.json()
        assert body["last_batch_sha"] is None
        assert body["last_batch_at"] is None

    async def test_list_defaults_missing_provider_to_local(self) -> None:
        """If the upstream proto returns ``provider=""`` the proxy surfaces 'local'."""
        app, _pool = _make_app(
            user_id="lister-1",
            list_return=_ListProjectsResp(
                projects=[
                    _ProtoProject(
                        id="p-x",
                        name="unset-provider",
                        path="",
                        canonical_url="local://p-x",
                        provider="",  # simulate older upstream row
                    ),
                ],
                pagination=_PaginationResp(total=1),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")

        assert resp.status_code == 200
        assert resp.json()["projects"][0]["provider"] == "local"


@pytest.mark.asyncio
class TestCreateProjectOwnerIdPassthrough:
    """T1.8.a: authenticated user_id must land on ProtoCreateProject.owner_id."""

    async def test_authenticated_user_id_becomes_owner_id(self) -> None:
        app, pool = _make_app(
            create_return=_CreateProjectResp(
                project=_ProtoProject(
                    id="p-1",
                    name="acme/alpha",
                    path="https://github.com/acme/alpha",
                    canonical_url="https://github.com/acme/alpha",
                    provider="github",
                    owner_id="user-uuid-1",
                    last_polled_sha="",
                ),
            ),
            user_id="user-uuid-1",
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={
                    "name": "acme/alpha",
                    "repository_url": "https://github.com/acme/alpha",
                    "canonical_url": "https://github.com/acme/alpha",
                    "provider": "github",
                    "provider_project_id": "acme/alpha",
                    "default_branch": "main",
                },
            )

        assert resp.status_code == 201
        body = resp.json()
        assert body["owner_id"] == "user-uuid-1"
        # last_polled_sha empty on creation → surfaced as null (matches the
        # "never polled" migration-009 invariant).
        assert body["last_polled_sha"] is None

        call = pool.state.create_project.await_args.args[0]
        assert call.owner_id == "user-uuid-1"

    async def test_missing_user_id_fails_closed_401(self) -> None:
        # ADR-041: owner is mandatory. A caller with no authenticated user_id
        # (unauth path / non-user token) cannot create an ownerless project —
        # the gateway fails closed with 401 instead of sending owner_id="".
        app, pool = _make_app(user_id=None)  # no fake middleware → no user_id
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects",
                json={"name": "legacy", "repository_url": "/srv/legacy"},
            )
        assert resp.status_code == 401  # noqa: PLR2004
        pool.state.create_project.assert_not_awaited()

    async def test_list_surfaces_owner_id_and_last_polled_sha(self) -> None:
        app, _pool = _make_app(
            user_id="lister-1",
            list_return=_ListProjectsResp(
                projects=[
                    _ProtoProject(
                        id="p-1",
                        name="acme/alpha",
                        path="https://github.com/acme/alpha",
                        canonical_url="https://github.com/acme/alpha",
                        provider="github",
                        owner_id="user-uuid-1",
                        last_polled_sha="abc123",
                    ),
                ],
                pagination=_PaginationResp(total=1),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        row = resp.json()["projects"][0]
        assert row["owner_id"] == "user-uuid-1"
        assert row["last_polled_sha"] == "abc123"


# --------------------------------------------------------------------------- #
# `current_branch` passthrough — gateway is now a thin proxy over              #
# state-service's ``Project.current_branch`` field. The actual git HEAD       #
# read lives in state-service (test in tests/unit/test_state_service); the    #
# gateway's only contract is "empty string maps to JSON null".                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCurrentBranchPassthrough:
    """Verifies the gateway forwards ``Project.current_branch`` from the
    state-service proto without doing its own filesystem I/O.

    Earlier in P-WD this routed through a gateway-side
    ``_read_local_head_branch`` helper that violated
    ``no-smart-api-gateway`` by reading ``.git/HEAD`` synchronously on
    the request path.  After the move, behaviour is observed only via
    the proto field — the gateway has no helper, no path interpretation,
    no filesystem awareness for this concern.
    """

    async def test_get_passes_through_branch_for_local_project(self) -> None:
        app, _pool = _make_app(
            get_return=_GetProjectResp(
                project=_ProtoProject(
                    id="p-local",
                    name="x",
                    path="/projects/x",
                    canonical_url="local://p-local",
                    provider="local",
                    default_branch="main",
                    current_branch="stable",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-local")
        assert resp.status_code == 200
        body = resp.json()
        assert body["current_branch"] == "stable"
        assert body["default_branch"] == "main"

    async def test_get_maps_empty_branch_to_none(self) -> None:
        # Forge-backed project: state-service leaves ``current_branch``
        # empty; gateway must surface that as JSON null so the UI's
        # "fall back to default_branch" path triggers.
        app, _pool = _make_app(
            get_return=_GetProjectResp(
                project=_ProtoProject(
                    id="p-gh",
                    name="acme/x",
                    path="https://github.com/acme/x",
                    canonical_url="https://github.com/acme/x",
                    provider="github",
                    default_branch="main",
                    current_branch="",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-gh")
        assert resp.status_code == 200
        assert resp.json()["current_branch"] is None

    async def test_list_passes_through_per_row(self) -> None:
        app, _pool = _make_app(
            user_id="lister-1",
            list_return=_ListProjectsResp(
                projects=[
                    _ProtoProject(
                        id="p-local",
                        name="local-1",
                        path="/projects/local-1",
                        canonical_url="local://p-local",
                        provider="local",
                        default_branch="main",
                        current_branch="stable",
                    ),
                    _ProtoProject(
                        id="p-gh",
                        name="acme/y",
                        path="https://github.com/acme/y",
                        canonical_url="https://github.com/acme/y",
                        provider="github",
                        default_branch="main",
                        current_branch="",
                    ),
                ],
                pagination=_PaginationResp(total=2),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        rows = resp.json()["projects"]
        assert rows[0]["current_branch"] == "stable"
        assert rows[1]["current_branch"] is None


@pytest.fixture
def _plain_member(monkeypatch: pytest.MonkeyPatch) -> None:
    """Caller with no manager flag and no grants — the deny baseline.

    ``_module_permissions`` makes the caller a Company Manager, who legitimately
    MAY configure a project in their company. An ownership/deny test would
    therefore prove nothing under it; this drops back to a plain member.
    """
    stub_permissions(monkeypatch)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_plain_member")
class TestUpdateProjectSettings:
    """PATCH /projects/{id}/settings — thin merge proxy + project-config gate
    (ADR-035, T8.2.d.2.a + .a.sec): owner, admin, company manager, or a
    ``project_feature:settings:edit`` grant."""

    async def test_owner_happy_path_threads_patch_and_returns_settings(self) -> None:
        app, pool = _make_app(
            user_id="user-1",
            # Project owned by the caller → gate passes.
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="user-1")),
            update_settings_return=_GetProjectResp(
                _ProtoProject(
                    id="p-1", name="demo", provider="local", owner_id="user-1",
                    settings_json='{"precommit": {"lint_command": "make lint"}}',
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings",
                json={"settings": {"precommit": {"lint_command": "make lint"}}},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["settings"]["precommit"]["lint_command"] == "make lint"
        call = pool.state.update_project_settings.await_args.args[0]
        assert call.project_id == "p-1"
        assert json.loads(call.settings_json) == {
            "precommit": {"lint_command": "make lint"},
        }

    async def test_admin_may_edit_non_owned_project(self) -> None:
        app, pool = _make_app(
            user_id="admin-1", user_role="admin",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 200
        pool.state.update_project_settings.assert_awaited_once()

    async def test_non_owner_non_admin_forbidden_and_update_not_called(self) -> None:
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 403
        pool.state.update_project_settings.assert_not_awaited()

    async def test_legacy_empty_owner_is_admin_only(self) -> None:
        # owner_id "" → non-admin denied (safe default).
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="")),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 403
        pool.state.update_project_settings.assert_not_awaited()

    # The point of the `settings` project_feature: a company can delegate
    # project configuration to a role without transferring ownership.
    async def test_settings_edit_grant_lets_a_non_owner_configure(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_effective(
            monkeypatch,
            grants=(
                Grant(
                    resource_type="project_feature",
                    scope_id="p-1",
                    feature="settings",
                    action="edit",
                    effect=1,
                ),
            ),
        )
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 200
        pool.state.update_project_settings.assert_awaited_once()

    # A grant on ANOTHER project must not leak across; scope is per-project.
    async def test_grant_scoped_to_another_project_does_not_apply(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_effective(
            monkeypatch,
            grants=(
                Grant(
                    resource_type="project_feature",
                    scope_id="p-OTHER",
                    feature="settings",
                    action="edit",
                    effect=1,
                ),
            ),
        )
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 403
        pool.state.update_project_settings.assert_not_awaited()

    # `view` opens the settings page; it must not authorize a write.
    async def test_settings_view_grant_alone_cannot_edit(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_effective(
            monkeypatch,
            grants=(
                Grant(
                    resource_type="project_feature",
                    scope_id="p-1",
                    feature="settings",
                    action="view",
                    effect=1,
                ),
            ),
        )
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 403
        pool.state.update_project_settings.assert_not_awaited()

    async def test_unauthenticated_returns_401_and_state_not_called(self) -> None:
        app, pool = _make_app()  # no user_id → no auth middleware
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 401
        pool.state.update_project_settings.assert_not_awaited()
        pool.state.get_project.assert_not_awaited()

    async def test_not_found_on_load_maps_to_404(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, pool = _make_app(
            user_id="user-1",
            get_project_exc=GRPCError(GRPCStatus.NOT_FOUND, "Project not found"),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/ghost/settings", json={"settings": {}},
            )
        assert resp.status_code == 404
        pool.state.update_project_settings.assert_not_awaited()

    async def test_invalid_argument_maps_to_400(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, _pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="user-1")),
            update_settings_exc=GRPCError(
                GRPCStatus.INVALID_ARGUMENT, "settings_json must be a JSON object",
            ),
        )
        async with await _client(app) as client:
            resp = await client.patch(
                "/api/v1/projects/p-1/settings", json={"settings": {}},
            )
        assert resp.status_code == 400

    async def test_missing_settings_field_is_422(self) -> None:
        app, pool = _make_app(user_id="user-1")
        async with await _client(app) as client:
            resp = await client.patch("/api/v1/projects/p-1/settings", json={})
        assert resp.status_code == 422
        pool.state.update_project_settings.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_plain_member")
class TestClearProjectData:
    """``POST /projects/{id}/clear-data`` — ownership-gated, handed to the orchestrator (ADR-180).

    It shipped with NO authorization at all: any authenticated caller who knew a project UUID
    could destroy another tenant's analysis. Gated owner-or-admin, mirroring
    ``update_project_settings`` — clearing is a routine pre-re-analysis step for the owner, so it
    is deliberately NOT admin-only like ``delete_project``.

    The work itself runs in the background and the answer is 202: the route used to purge the
    graph and vectors inline, under a 120 s deadline a large project never met, and to delete
    whatever the analysis or a person had written under the project id. What a clear removed and
    kept now reaches the reader as ``ProjectResponse.last_clear`` (the projection gate holds it).
    """

    async def test_owner_asks_and_the_gateway_deletes_nothing_itself(self) -> None:
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="user-1")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/clear-data")
        assert resp.status_code == 202, resp.text
        assert resp.json() == {
            "kind": "clear", "workflow_id": "project-purge-clear-p-1", "started": True,
        }
        asked = pool.orchestrator.purge_project.await_args.args[0]
        assert (asked.project_id, asked.kind, asked.requested_by) == ("p-1", "clear", "user-1")
        pool.graph.delete_project_data.assert_not_awaited()
        pool.graph.purge_project_data_batch.assert_not_awaited()
        pool.vector.delete_project_data.assert_not_awaited()

    async def test_admin_may_clear_non_owned_project(self) -> None:
        app, pool = _make_app(
            user_id="admin-1", user_role="admin",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/clear-data")
        assert resp.status_code == 202
        pool.orchestrator.purge_project.assert_awaited_once()

    async def test_non_owner_non_admin_forbidden_and_nothing_asked(self) -> None:
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/clear-data")
        assert resp.status_code == 403
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_legacy_empty_owner_is_admin_only(self) -> None:
        app, pool = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/clear-data")
        assert resp.status_code == 403
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_unauthenticated_returns_401_before_any_lookup(self) -> None:
        app, pool = _make_app()  # no user_id → no auth middleware
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/clear-data")
        assert resp.status_code == 401
        pool.state.get_project.assert_not_awaited()
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_missing_project_maps_to_404(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, pool = _make_app(
            user_id="user-1",
            get_project_exc=GRPCError(GRPCStatus.NOT_FOUND, "Project not found"),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/ghost/clear-data")
        assert resp.status_code == 404
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_a_deletion_under_way_is_a_conflict_in_the_server_s_words(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        said = "the project is being deleted; a clear cannot replace a running deletion"
        app, _ = _make_app(
            user_id="user-1",
            get_return=_GetProjectResp(_ProtoProject(id="p-1", owner_id="user-1")),
            purge_exc=GRPCError(GRPCStatus.FAILED_PRECONDITION, said),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects/p-1/clear-data")
        assert resp.status_code == 409
        assert resp.json()["detail"] == said


@pytest.mark.asyncio
class TestForgeLink:
    """``POST /projects/{id}/forge-link`` — Tier 2 manual forge-link.

    Thin proxy over ``UpdateProjectForgeIdentity``, ownership-gated.
    """

    _BODY = {
        "provider": "gitlab",
        "provider_repo_id": "42",
        "canonical_url": "https://gl.example/x/y.git",
    }

    async def test_owner_links_and_forwards_identity(self) -> None:
        app, pool = _make_app(
            user_id="owner-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", owner_id="owner-1"),
            ),
            forge_link_return=_GetProjectResp(
                project=_ProtoProject(
                    id="p-1", name="proj", provider="gitlab",
                    provider_project_id="42",
                    canonical_url="https://gl.example/x/y.git",
                    owner_id="owner-1",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link", json=self._BODY,
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["provider"] == "gitlab"
        assert data["provider_project_id"] == "42"
        # provider_repo_id maps onto the proto ``provider_project_id`` field.
        req = pool.state.update_project_forge_identity.await_args.args[0]
        assert req.project_id == "p-1"
        assert req.provider == "gitlab"
        assert req.provider_project_id == "42"
        assert req.canonical_url == "https://gl.example/x/y.git"
        # Project already has an owner (= caller) → ownership not re-stamped
        # (empty owner_id leaves the column untouched).
        assert req.owner_id == ""

    async def test_link_claims_ownership_when_owner_less(self) -> None:
        # Admin links a legacy owner-less project → ownership is stamped to the
        # linking user so the project's forge token can be minted directly
        # rather than leaning on the admin fallback.
        app, pool = _make_app(
            user_id="admin-1", user_role="admin",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", owner_id=""),
            ),
            forge_link_return=_GetProjectResp(
                project=_ProtoProject(
                    id="p-1", name="proj", provider="gitlab",
                    provider_project_id="42",
                    canonical_url="https://gl.example/x/y.git",
                    owner_id="admin-1",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link", json=self._BODY,
            )
        assert resp.status_code == 200
        req = pool.state.update_project_forge_identity.await_args.args[0]
        assert req.owner_id == "admin-1"

    async def test_non_owner_is_403_and_does_not_persist(self) -> None:
        app, pool = _make_app(
            user_id="intruder",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", owner_id="owner-1"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link", json=self._BODY,
            )
        assert resp.status_code == 403
        pool.state.update_project_forge_identity.assert_not_awaited()

    async def test_admin_may_link_others_project(self) -> None:
        app, pool = _make_app(
            user_id="admin-1", user_role="admin",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", owner_id="someone-else"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link", json=self._BODY,
            )
        assert resp.status_code == 200
        pool.state.update_project_forge_identity.assert_awaited_once()
        # An existing (other) owner is preserved — admin linking never steals
        # ownership (empty owner_id leaves the column untouched).
        req = pool.state.update_project_forge_identity.await_args.args[0]
        assert req.owner_id == ""

    async def test_canonical_url_collision_is_409(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, _pool = _make_app(
            user_id="owner-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", owner_id="owner-1"),
            ),
            forge_link_exc=GRPCError(
                GRPCStatus.ALREADY_EXISTS, "canonical_url already claimed",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link", json=self._BODY,
            )
        assert resp.status_code == 409

    async def test_unauthenticated_is_401(self) -> None:
        app, pool = _make_app(user_id=None)  # no fake auth middleware
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link", json=self._BODY,
            )
        assert resp.status_code == 401
        pool.state.update_project_forge_identity.assert_not_awaited()

    async def test_rejects_local_provider_at_schema_layer(self) -> None:
        app, _pool = _make_app(user_id="owner-1")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects/p-1/forge-link",
                json={**self._BODY, "provider": "local"},
            )
        assert resp.status_code == 422  # Literal["gitlab","github"] forbids local


@pytest.mark.asyncio
class TestTheListingPages:
    """``GET /projects`` reads every page (ADR-180).

    It read the first page of 50 and stopped: a company's 51st project was in no listing — not on
    the dashboard, not in the MCP ``list_projects`` tool, not in the hooks' project resolution.
    """

    async def test_it_reads_past_the_first_page(self) -> None:
        total = 450
        pages: list[int] = []

        async def list_projects(request: Any) -> ListProjectsResponse:  # noqa: ANN401
            page, size = request.pagination.page, request.pagination.page_size
            pages.append(page)
            ids = [f"p-{i:03d}" for i in range(total)][(page - 1) * size: page * size]
            return ListProjectsResponse(
                projects=[_ProtoProject(id=pid, name=pid, company_id="co-1") for pid in ids],
                pagination=_PaginationResp(total=total, page=page, page_size=size),
            )

        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="co-1")
        pool.state.list_projects = AsyncMock(side_effect=list_projects)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        body = resp.json()
        assert (len(body["projects"]), body["total"]) == (450, 450)
        assert pages == [1, 2, 3]

    async def test_a_project_being_deleted_is_listed_only_when_asked(self) -> None:
        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="co-1")
        async with await _client(app) as client:
            await client.get("/api/v1/projects")
            await client.get("/api/v1/projects?include_deleting=true")
        asked = [c.args[0].include_deleting for c in pool.state.list_projects.await_args_list]
        assert asked == [False, True]


@pytest.mark.asyncio
class TestTenantIsolation:
    """ADR-041 phase 3.3.a: ``GET /projects`` is scoped to the active company and
    ``POST /projects`` stamps it, so projects never leak across tenants."""

    async def test_non_admin_list_scopes_to_active_company(self) -> None:
        app, pool = _make_app(user_id="u-1", user_role="user", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        sent = pool.state.list_projects.await_args.args[0]
        assert sent.scope == TenantScope(company_id="co-1")

    async def test_admin_list_is_scoped_to_the_active_company_too(self) -> None:
        """The active company is the lens, for everyone.

        A platform admin used to get an empty filter, i.e. every tenant at once.
        That made the company switcher a no-op on this screen while it worked on
        the VM page, and showed an admin "inside" one company another company's
        projects as if they were hers (measured 2026-07-28: 12 Acme rows and 9
        from a second tenant, in a single list). Admin privilege means they may
        ENTER any company — reaching a specific project by id keeps its own
        bypass.
        """
        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        sent = pool.state.list_projects.await_args.args[0]
        assert sent.scope == TenantScope(company_id="co-1")

    async def test_non_admin_without_company_fail_closes(self) -> None:
        # No active company (e.g. an aic_ token not yet company-bound) → empty
        # list, and state-service is NOT queried (no "list all tenants" leak).
        app, pool = _make_app(user_id="u-1", user_role="user", company_id="")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        assert resp.json() == {"projects": [], "total": 0}
        pool.state.list_projects.assert_not_awaited()

    async def test_admin_without_company_fail_closes_too(self) -> None:
        """No privileged escape hatch — an empty filter means "all tenants",
        which is precisely the leak being removed."""
        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        assert resp.json() == {"projects": [], "total": 0}
        pool.state.list_projects.assert_not_awaited()


@pytest.mark.asyncio
class TestCrossCompanyResolution:
    """``all_companies`` exists so a project NAME can be turned into the id a
    platform admin may already act on. Scoping the list made "what is there"
    correct but also broke name→id lookup across tenants, which was never a
    security boundary: the admin reads and writes those projects by id anyway.
    """

    async def test_admin_may_ask_for_every_tenant(self) -> None:
        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=true")
        assert resp.status_code == 200
        sent = pool.state.list_projects.await_args.args[0]
        assert sent.scope == TenantScope(all_companies=True)

    async def test_a_non_admin_spans_the_companies_they_belong_to(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Belonging to more than one company is ordinary, not exotic.

        The flag used to be silently ignored for anyone but a platform admin, so
        a member of two companies asking "show me what I can reach" got one
        company's worth of answer — and a project that ``resolve_project`` would
        happily resolve was missing from the list. On 2026-07-31 that gap sent
        knowledge into a different tenant's project: absent from the listing read
        as "does not exist".
        """
        _patch_effective(monkeypatch, is_company_manager=True)
        app, pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            memberships=("co-1", "co-2"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=true")
        assert resp.status_code == 200
        sent = [c.args[0].scope for c in pool.state.list_projects.await_args_list]
        assert [s.company_id for s in sent] == ["co-1", "co-2"]
        # Never the cross-tenant pass — that is "every tenant", and a non-admin
        # asking to span may only reach the companies they belong to.
        assert not any(s.all_companies for s in sent)

    async def test_the_active_company_comes_first(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Consumers take the FIRST name match — the MCP resolver and the Claude
        Code hooks both do. Two of a caller's companies may each hold a project
        called ``api``; the one they are working inside must answer, not whichever
        company authz happened to list first."""
        _patch_effective(monkeypatch, is_company_manager=True)
        app, pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-2",
            memberships=("co-1", "co-2", "co-3"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=true")
        assert resp.status_code == 200
        asked = [
            c.args[0].scope.company_id
            for c in pool.state.list_projects.await_args_list
        ]
        assert asked[0] == "co-2"
        assert sorted(asked) == ["co-1", "co-2", "co-3"]

    async def test_a_non_admin_default_stays_on_the_active_company(self) -> None:
        """Without the flag nothing changed: the UI still shows one tenant."""
        app, pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            memberships=("co-1", "co-2"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        asked = [
            c.args[0].scope.company_id
            for c in pool.state.list_projects.await_args_list
        ]
        assert asked == ["co-1"]
        pool.authz.list_companies_for_user.assert_not_awaited()

    async def test_permissions_are_evaluated_per_company(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The caller's grants differ between their companies; reusing one
        company's effective set for another is how a cross-tenant listing
        leaks."""
        asked_for: list[str] = []

        async def _eff(_pool: object, _uid: str, cid: str) -> EffectivePermissions:
            asked_for.append(cid)
            return EffectivePermissions(
                is_company_manager=True, grants=(), access_enabled=True,
            )

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, _pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            memberships=("co-1", "co-2"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=true")
        assert resp.status_code == 200
        assert asked_for == ["co-1", "co-2"]

    async def test_a_company_the_caller_is_frozen_in_contributes_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A suspended membership must drop that company only — not abort the
        whole listing, which is what an early `return` would do."""

        async def _eff(_pool: object, _uid: str, cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=True, grants=(), access_enabled=cid == "co-2",
            )

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            memberships=("co-1", "co-2"),
            list_return=_ListProjectsResp(
                projects=[_ProtoProject(id="p-2", name="beta")],
                pagination=_PaginationResp(total=1),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=true")
        assert resp.status_code == 200
        # co-1 dropped, co-2 kept — one project, not zero and not two.
        assert [p["id"] for p in resp.json()["projects"]] == ["p-2"]

    async def test_no_memberships_yields_an_empty_list_not_every_tenant(self) -> None:
        """The fail-open trap: "nothing to scope by" must never become "no
        filter", which state-service reads as every company."""
        app, pool = _make_app(user_id="u-1", user_role="user", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=true")
        assert resp.status_code == 200
        assert resp.json() == {"projects": [], "total": 0}
        pool.state.list_projects.assert_not_awaited()

    async def test_the_default_stays_scoped_for_an_admin(self) -> None:
        """The widening must be asked for. The UI never asks, so the dashboard
        keeps showing one company at a time."""
        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        assert pool.state.list_projects.await_args.args[0].scope == TenantScope(
            company_id="co-1",
        )

    async def test_false_is_the_same_as_absent(self) -> None:
        app, pool = _make_app(user_id="admin-1", user_role="admin", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects?all_companies=false")
        assert resp.status_code == 200
        assert pool.state.list_projects.await_args.args[0].scope == TenantScope(
            company_id="co-1",
        )

    async def test_create_stamps_active_company(self) -> None:
        app, pool = _make_app(user_id="u-1", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/projects", json={"name": "new", "repository_url": "/tmp/x"},
            )
        assert resp.status_code == 201
        sent = pool.state.create_project.await_args.args[0]
        assert sent.company_id == "co-1"

    # GET /projects/{id} — single-get must be tenant-scoped too, not just the
    # list (else the chat bridge could resolve, and chat about, a cross-company
    # project; conventions/knowledge for it are already gated).

    async def test_get_by_id_hides_cross_company_project_as_404(self) -> None:
        app, pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", name="x", company_id="co-2"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-1")
        assert resp.status_code == 404

    async def test_get_by_id_allows_same_company(self) -> None:
        app, _pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", name="x", company_id="co-1"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-1")
        assert resp.status_code == 200
        assert resp.json()["id"] == "p-1"

    async def test_admin_get_by_id_sees_any_company(self) -> None:
        app, _pool = _make_app(
            user_id="admin-1", user_role="admin", company_id="co-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", name="x", company_id="co-2"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-1")
        assert resp.status_code == 200

    async def test_get_by_id_legacy_empty_company_visible(self) -> None:
        # A project with no company_id (admin-created outside a tenant) keeps the
        # existing "not hidden" semantics (mirrors enforce_project_permission).
        app, _pool = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", name="x", company_id=""),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-1")
        assert resp.status_code == 200


@pytest.mark.asyncio
class TestProjectVisibility:
    """ADR-041 phase 6.2: a regular member sees only projects they hold a role for.

    Visibility derives from the effective ``project_feature`` grants — a
    project-scoped role (scope = project id), a global Full Access role
    (scope = '*'), the owner bypass, or the Company Manager / platform-admin
    bypass. Deny-override still applies per project.
    """

    def _two_projects(self) -> _ListProjectsResp:
        return _ListProjectsResp(
            projects=[
                _ProtoProject(id="p-1", name="alpha", company_id="co-1"),
                _ProtoProject(id="p-2", name="beta", company_id="co-1"),
            ],
            pagination=_PaginationResp(total=2),
        )

    async def test_list_shows_only_projects_with_a_role(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A role tied to p-1 (project-scoped grant) → p-1 visible, p-2 hidden.
        _patch_effective(
            monkeypatch,
            grants=(Grant("project_feature", "p-1", "code", "view", 1),),
        )
        app, _ = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            list_return=self._two_projects(),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        body = resp.json()
        assert [p["id"] for p in body["projects"]] == ["p-1"]
        assert body["total"] == 1

    async def test_list_full_access_wildcard_sees_all(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_effective(
            monkeypatch,
            grants=(Grant("project_feature", "*", "code", "view", 1),),
        )
        app, _ = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            list_return=self._two_projects(),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert [p["id"] for p in resp.json()["projects"]] == ["p-1", "p-2"]

    async def test_list_owner_sees_own_without_grant(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # No grants at all, but the caller owns p-2 → p-2 visible, p-1 hidden.
        _patch_effective(monkeypatch, grants=())
        listing = _ListProjectsResp(
            projects=[
                _ProtoProject(id="p-1", name="alpha", company_id="co-1"),
                _ProtoProject(id="p-2", name="beta", company_id="co-1", owner_id="u-1"),
            ],
            pagination=_PaginationResp(total=2),
        )
        app, _ = _make_app(
            user_id="u-1", user_role="user", company_id="co-1", list_return=listing,
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert [p["id"] for p in resp.json()["projects"]] == ["p-2"]

    async def test_list_specific_deny_beats_wildcard(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Full Access wildcard allow, but p-2 explicitly denied → p-2 drops out.
        _patch_effective(
            monkeypatch,
            grants=(
                Grant("project_feature", "*", "code", "view", 1),
                Grant("project_feature", "p-2", "code", "view", 0),
            ),
        )
        app, _ = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            list_return=self._two_projects(),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects")
        assert [p["id"] for p in resp.json()["projects"]] == ["p-1"]

    async def test_get_hidden_project_is_404(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_effective(monkeypatch, grants=())  # no role for this project
        app, _ = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", name="x", company_id="co-1"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-1")
        assert resp.status_code == 404

    async def test_get_visible_with_project_role(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_effective(
            monkeypatch,
            grants=(Grant("project_feature", "p-1", "knowledge", "view", 1),),
        )
        app, _ = _make_app(
            user_id="u-1", user_role="user", company_id="co-1",
            get_return=_GetProjectResp(
                project=_ProtoProject(id="p-1", name="x", company_id="co-1"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/projects/p-1")
        assert resp.status_code == 200
        assert resp.json()["id"] == "p-1"


@pytest.mark.asyncio
class TestCreateProjectSourceGate:
    """ADR-041 phase 3.4.b: disk-create and forge-create are gated separately, so a
    role can be allowed one source and denied the other."""

    _FORGE_BODY = {
        "name": "acme/alpha",
        "repository_url": "https://github.com/acme/alpha",
        "canonical_url": "https://github.com/acme/alpha",
        "provider": "github",
        "provider_project_id": "acme/alpha",
        "default_branch": "main",
    }
    _DISK_BODY = {"name": "local-1", "repository_url": "/tmp/local-1"}

    async def test_disk_source_checks_disk_create(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _pool = _make_app(user_id="u-1", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._DISK_BODY)
        assert resp.status_code == 201
        gate = [k for k in calls if k.get("resource_type") == "project_create"]
        assert len(gate) == 1
        assert gate[0]["feature"] == "disk"
        assert gate[0]["action"] == "create"

    async def test_forge_source_checks_forge_create(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[dict[str, Any]] = []

        async def _rec(_pool: object, **kw: Any) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _pool = _make_app(user_id="u-1", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._FORGE_BODY)
        assert resp.status_code == 201
        gate = [k for k in calls if k.get("resource_type") == "project_create"]
        assert len(gate) == 1
        assert gate[0]["feature"] == "forge"

    async def test_denied_source_403_and_no_create(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, pool = _make_app(user_id="u-1", company_id="co-1")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._FORGE_BODY)
        assert resp.status_code == 403
        pool.state.create_project.assert_not_awaited()

    async def test_project_cap_reached_maps_402(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # ADR-042: state-service raises RESOURCE_EXHAUSTED at the per-company
        # project cap → 402 Payment Required.
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, _pool = _make_app(
            user_id="u-1", company_id="co-1",
            create_exc=GRPCError(GRPCStatus.RESOURCE_EXHAUSTED, "project limit reached (2/2)"),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._DISK_BODY)
        assert resp.status_code == 402  # noqa: PLR2004

    async def test_the_extension_may_refuse_the_company_a_new_project(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """ADR-230: the gateway extension is asked before the project is created."""
        from fastapi import HTTPException

        class _Refuses(GatewayExtension):
            async def admit_company_work(self, company_id: str) -> None:
                raise HTTPException(status_code=403, detail=f"refused for {company_id}")

        app, pool = _make_app(user_id="u-1", company_id="co-1")
        app.state.extension = _Refuses()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._DISK_BODY)
        assert resp.status_code == 403  # noqa: PLR2004
        assert resp.json()["detail"] == "refused for co-1"
        pool.state.create_project.assert_not_awaited()

    async def test_a_company_the_platform_refuses_a_project_maps_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, _pool = _make_app(
            user_id="u-1", company_id="co-1",
            create_exc=GRPCError(GRPCStatus.FAILED_PRECONDITION, "the platform refuses this company a project"),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._DISK_BODY)
        assert resp.status_code == 403  # noqa: PLR2004

    async def test_repository_already_connected_maps_409_with_the_server_text(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # ADR-046: ``canonical_url`` is unique install-wide, so connecting a
        # repository already held elsewhere is a CALLER fault. It used to fall
        # through to the anonymous 500 — leaving the user with a server error
        # and no hint that the repository was simply taken.
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        held = (
            "Repository https://gl.example.com/odoo/northwind.git is already "
            "connected to project 'odoo/northwind' (a4000000)."
        )
        app, _pool = _make_app(
            user_id="u-1", company_id="co-1",
            create_exc=GRPCError(GRPCStatus.ALREADY_EXISTS, held),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/projects", json=self._FORGE_BODY)
        assert resp.status_code == 409  # noqa: PLR2004
        assert resp.json()["detail"] == held
