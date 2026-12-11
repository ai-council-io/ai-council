"""Tests for the /api/v1/dashboard/overview aggregator route.

The endpoint fans out to state-service (project list + per-project jobs)
and graph-service (per-project stats), summing into the four hero tiles.
A misanalysed project must not 500 the whole dashboard — these tests pin
both the happy-path aggregation and the per-project failure isolation.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.tenant_scope import TenantScope
from api_gateway.routes.dashboard import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


@dataclass
class _PaginationResp:
    total: int = 0


@dataclass
class _ProtoProject:
    id: str = ""


@dataclass
class _ListProjectsResp:
    projects: list[_ProtoProject] = field(default_factory=list)
    pagination: _PaginationResp | None = None


@dataclass
class _ProtoJob:
    id: str = ""
    status: int = 0


@dataclass
class _ListJobsResp:
    jobs: list[_ProtoJob] = field(default_factory=list)
    pagination: _PaginationResp | None = None


@dataclass
class _GraphStatsResp:
    json_payload: str = "{}"


def _make_app(
    *,
    projects: list[str],
    stats_by_project: dict[str, dict] | None = None,
    jobs_by_project: dict[str, list[int]] | None = None,
    list_projects_exc: BaseException | None = None,
    get_stats_exc_for: set[str] | None = None,
    list_jobs_exc_for: set[str] | None = None,
    user_role: str = "admin",
    # A real request always carries an active company (login resolves one for
    # every caller), and without one the endpoint now fail-closes to zeros —
    # so the default here must be a company, or every aggregation test would
    # be asserting against the fail-closed path instead of the real one.
    company_id: str = "co-default",
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with state + graph gRPC pools mocked.

    ``stats_by_project`` is the per-project payload returned by
    ``graph.get_stats``. ``jobs_by_project`` is a list of job ``status``
    ints returned by ``state.list_jobs``. The ``*_exc_for`` sets force a
    raise for specific project IDs to exercise the per-project failure
    isolation path.
    """
    stats_by_project = stats_by_project or {}
    jobs_by_project = jobs_by_project or {}
    get_stats_exc_for = get_stats_exc_for or set()
    list_jobs_exc_for = list_jobs_exc_for or set()

    app = FastAPI()

    pool = MagicMock()

    mock_state = AsyncMock()
    mock_state.list_projects = AsyncMock(
        return_value=_ListProjectsResp(
            projects=[_ProtoProject(id=pid) for pid in projects],
            pagination=_PaginationResp(total=len(projects)),
        ),
        side_effect=list_projects_exc,
    )

    async def _list_jobs(req):  # type: ignore[no-untyped-def]
        if req.project_id in list_jobs_exc_for:
            raise RuntimeError(f"jobs unavailable for {req.project_id}")
        statuses = jobs_by_project.get(req.project_id, [])
        return _ListJobsResp(jobs=[_ProtoJob(status=s) for s in statuses])

    mock_state.list_jobs = AsyncMock(side_effect=_list_jobs)

    mock_graph = AsyncMock()

    async def _get_stats(req):  # type: ignore[no-untyped-def]
        if req.project_id in get_stats_exc_for:
            raise RuntimeError(f"stats unavailable for {req.project_id}")
        payload = stats_by_project.get(req.project_id, {})
        return _GraphStatsResp(json_payload=json.dumps(payload))

    mock_graph.get_stats = AsyncMock(side_effect=_get_stats)

    pool.state = mock_state
    pool.graph = mock_graph
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()

    app.state.grpc_pool = pool

    # Stamp the identity the AuthMiddleware would set, so the route's tenant
    # scoping (ADR-041) has a role + active company to read. Every caller is
    # scoped to their active company now, admins included, so the role only
    # matters to the tests that assert on it.
    @app.middleware("http")
    async def _stamp_identity(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_role = user_role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestDashboardOverview:
    async def test_returns_zeros_when_no_projects(self) -> None:
        app, _ = _make_app(projects=[])
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")

        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "total_projects": 0,
            "total_loc": 0,
            "active_analyses": 0,
            "major_smells": 0,
        }

    async def test_aggregates_loc_smells_and_active_jobs_across_projects(self) -> None:
        app, _ = _make_app(
            projects=["p1", "p2", "p3"],
            stats_by_project={
                "p1": {"total_loc": 1000, "major_smells": 2},
                "p2": {"total_loc": 5000, "major_smells": 0},
                "p3": {"total_loc": 200, "major_smells": 1},
            },
            # PENDING=1, RUNNING=2, COMPLETED=3, FAILED=4, CANCELLED=5
            jobs_by_project={
                "p1": [2, 3, 3],          # 1 running
                "p2": [1, 2, 4],          # 1 pending, 1 running → 2 active
                "p3": [3, 5],             # 0 active
            },
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")

        assert resp.status_code == 200
        body = resp.json()
        assert body["total_projects"] == 3
        assert body["total_loc"] == 6200
        assert body["major_smells"] == 3
        assert body["active_analyses"] == 3

    async def test_per_project_stats_failure_does_not_500_the_dashboard(self) -> None:
        """A graph-service hiccup on one project must not collapse the tile."""
        app, _ = _make_app(
            projects=["good", "bad"],
            stats_by_project={
                "good": {"total_loc": 100, "major_smells": 1},
            },
            get_stats_exc_for={"bad"},
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")

        assert resp.status_code == 200
        body = resp.json()
        # ``good`` contributes; ``bad`` is silently skipped.
        assert body["total_projects"] == 2
        assert body["total_loc"] == 100
        assert body["major_smells"] == 1

    async def test_per_project_jobs_failure_isolated(self) -> None:
        app, _ = _make_app(
            projects=["good", "bad"],
            stats_by_project={
                "good": {"total_loc": 0, "major_smells": 0},
                "bad": {"total_loc": 0, "major_smells": 0},
            },
            jobs_by_project={"good": [2]},
            list_jobs_exc_for={"bad"},
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")

        assert resp.status_code == 200
        assert resp.json()["active_analyses"] == 1

    async def test_list_projects_failure_is_503(self) -> None:
        """When the project list itself can't be fetched, surface 503."""
        app, _ = _make_app(
            projects=[],
            list_projects_exc=RuntimeError("state-service unavailable"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")
        assert resp.status_code == 503

    async def test_active_status_set_excludes_terminal_states(self) -> None:
        """Only PENDING(1) + RUNNING(2) count as active — never 3/4/5."""
        app, _ = _make_app(
            projects=["p1"],
            stats_by_project={"p1": {"total_loc": 0, "major_smells": 0}},
            jobs_by_project={"p1": [3, 4, 5, 0]},   # all terminal/unspecified
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")
        assert resp.json()["active_analyses"] == 0

    async def test_admin_aggregates_only_the_active_company(self) -> None:
        """The tiles sit directly above the project list on the same screen, so
        they must count exactly what that list shows. An admin used to get
        deployment-wide totals over a company-scoped list — a tile counting rows
        the user cannot see is worse than no tile."""
        app, pool = _make_app(
            projects=["p1"], user_role="admin", company_id="co-x",
            stats_by_project={"p1": {"total_loc": 7, "major_smells": 1}},
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")
        assert resp.status_code == 200
        assert pool.state.list_projects.await_args.args[0].scope == TenantScope(
            company_id="co-x",
        )

    async def test_admin_without_company_fail_closed(self) -> None:
        """Same fail-closed rule as everyone: an empty filter means all tenants."""
        app, pool = _make_app(projects=["p1"], user_role="admin", company_id="")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")
        assert resp.status_code == 200
        assert resp.json()["total_projects"] == 0
        pool.state.list_projects.assert_not_awaited()

    async def test_non_admin_scopes_to_active_company(self) -> None:
        # F5: non-admin → only their active company's projects are aggregated.
        app, pool = _make_app(
            projects=["p1"], user_role="user", company_id="co-x",
            stats_by_project={"p1": {"total_loc": 7, "major_smells": 1}},
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")
        assert resp.status_code == 200
        assert pool.state.list_projects.await_args.args[0].scope == TenantScope(
            company_id="co-x",
        )

    async def test_non_admin_without_company_fail_closed(self) -> None:
        # F5: non-admin with no active company → zeros, backend NOT queried
        # (an empty filter downstream would mean "all tenants").
        app, pool = _make_app(projects=["p1"], user_role="user", company_id="")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/dashboard/overview")
        assert resp.status_code == 200
        assert resp.json()["total_projects"] == 0
        pool.state.list_projects.assert_not_awaited()
