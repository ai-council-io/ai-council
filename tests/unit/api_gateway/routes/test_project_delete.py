"""Tests for ``DELETE /api/v1/projects/{id}`` — defense-in-depth, then handed over (ADR-180).

Before anything starts, three layers: the admin guard, type-to-confirm, and an audit line. Then
the route asks the orchestrator to delete the project and answers 202 — it deletes nothing
itself. It used to: graph, vectors, clone directory and row inline, under a 120 s deadline, and
when the graph purge ran out it deleted the row anyway and answered 204. On 2026-09-28 that left
78 204 of a deleted project's 123 204 nodes with no owner, and the clone it "removed" was a
directory the gateway cannot even see (`/clones` lives in the orchestrator's volume).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.orchestrator.v1 import PurgeProjectResponse
from api_gateway.routes.projects import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

# --------------------------------------------------------------------------- #
# Test doubles                                                                #
# --------------------------------------------------------------------------- #


@dataclass
class _ProtoProject:
    id: str = ""
    name: str = ""
    path: str = ""
    languages: list[str] = field(default_factory=list)
    canonical_url: str = ""
    provider: str = ""
    provider_project_id: str = ""
    default_branch: str = ""
    owner_id: str = ""
    last_polled_sha: str = ""
    local_clone_path: str = ""


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


def _make_app(
    *,
    project: _ProtoProject | None = None,
    get_exc: BaseException | None = None,
    purge_exc: BaseException | None = None,
    started: bool = True,
    user_id: str | None = "admin-uuid",
    user_role: str | None = "admin",
) -> tuple[FastAPI, MagicMock]:
    """Build a FastAPI app with mocked grpc_pool + auth middleware.

    ``user_role=None`` (or any non-"admin") triggers the ``require_admin``
    guard's 403 path. ``user_id=None`` skips the middleware entirely so the
    route falls through with no ``request.state.user_id``.
    """
    app = FastAPI()
    pool = MagicMock()

    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(
        return_value=_GetProjectResp(project=project or _ProtoProject(id="p-1", name="default")),
        side_effect=get_exc,
    )
    pool.orchestrator = AsyncMock()
    pool.orchestrator.purge_project = AsyncMock(
        return_value=PurgeProjectResponse(
            workflow_id="project-purge-delete-p-1", started=started,
        ),
        side_effect=purge_exc,
    )
    # Present so a regression that goes back to deleting inline is SEEN, not a MagicMock crash.
    pool.graph = AsyncMock()
    pool.vector = AsyncMock()
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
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


async def _delete(app: FastAPI, project_id: str = "p-1", **body: object) -> object:
    async with await _client(app) as client:
        return await client.request(
            "DELETE", f"/api/v1/projects/{project_id}", json=body or {"confirm_name": "default"},
        )


# --------------------------------------------------------------------------- #
# 1. Admin guard                                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestAdminGate:
    async def test_non_admin_user_gets_403(self) -> None:
        app, pool = _make_app(user_role="user")
        resp = await _delete(app)
        assert resp.status_code == 403  # type: ignore[attr-defined]
        # Guard rejects BEFORE any RPC.
        pool.state.get_project.assert_not_awaited()
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_unauthenticated_user_gets_403(self) -> None:
        # No middleware → require_admin reads role from default ("user").
        app, pool = _make_app(user_id=None)
        resp = await _delete(app, confirm_name="anything")
        assert resp.status_code == 403  # type: ignore[attr-defined]
        pool.state.get_project.assert_not_awaited()
        pool.orchestrator.purge_project.assert_not_awaited()


# --------------------------------------------------------------------------- #
# 2. Type-to-confirm                                                          #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestTypeToConfirm:
    async def test_missing_body_returns_422(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.request("DELETE", "/api/v1/projects/p-1")
        assert resp.status_code == 422

    async def test_missing_confirm_name_field_returns_422(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.request("DELETE", "/api/v1/projects/p-1", json={})
        assert resp.status_code == 422

    async def test_empty_confirm_name_returns_422(self) -> None:
        # Field(min_length=1) rejects empty string at the schema layer.
        app, _ = _make_app()
        resp = await _delete(app, confirm_name="")
        assert resp.status_code == 422  # type: ignore[attr-defined]

    async def test_wrong_confirm_name_returns_400(self) -> None:
        app, pool = _make_app(project=_ProtoProject(id="p-1", name="real-name"))
        resp = await _delete(app, confirm_name="WRONG-name")
        assert resp.status_code == 400  # type: ignore[attr-defined]
        assert "confirm_name" in resp.json()["detail"]  # type: ignore[attr-defined]
        pool.state.get_project.assert_awaited_once()
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_confirm_name_match_is_case_sensitive(self) -> None:
        app, pool = _make_app(project=_ProtoProject(id="p-1", name="MyProject"))
        resp = await _delete(app, confirm_name="myproject")
        assert resp.status_code == 400  # type: ignore[attr-defined]
        pool.orchestrator.purge_project.assert_not_awaited()


# --------------------------------------------------------------------------- #
# 3. Handed over, not done inline                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestHandedOver:
    async def test_the_orchestrator_is_asked_and_the_answer_is_202(self) -> None:
        app, pool = _make_app(project=_ProtoProject(id="p-1", name="alpha"))
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 202  # type: ignore[attr-defined]
        assert resp.json() == {  # type: ignore[attr-defined]
            "kind": "delete", "workflow_id": "project-purge-delete-p-1", "started": True,
        }
        asked = pool.orchestrator.purge_project.await_args.args[0]
        assert (asked.project_id, asked.kind, asked.requested_by) == ("p-1", "delete", "admin-uuid")

    async def test_the_gateway_deletes_nothing_itself(self, tmp_path: Path) -> None:
        clone_dir = tmp_path / "clones" / "p-1"
        clone_dir.mkdir(parents=True)
        (clone_dir / "README.md").write_text("hello")
        app, pool = _make_app(
            project=_ProtoProject(id="p-1", name="alpha", local_clone_path=str(clone_dir)),
        )
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 202  # type: ignore[attr-defined]
        pool.state.delete_project.assert_not_awaited()
        pool.graph.delete_project_data.assert_not_awaited()
        pool.graph.purge_project_data_batch.assert_not_awaited()
        pool.vector.delete_project_data.assert_not_awaited()
        assert (clone_dir / "README.md").exists()

    async def test_asking_again_joins_the_running_deletion(self) -> None:
        app, pool = _make_app(project=_ProtoProject(id="p-1", name="alpha"), started=False)
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 202  # type: ignore[attr-defined]
        assert resp.json()["started"] is False  # type: ignore[attr-defined]
        pool.orchestrator.purge_project.assert_awaited_once()


# --------------------------------------------------------------------------- #
# 4. Refusals reach the caller as the server said them                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestRefusals:
    async def test_unknown_project_returns_404_and_nothing_is_asked(self) -> None:
        app, pool = _make_app(get_exc=GRPCError(GRPCStatus.NOT_FOUND, "no such project"))
        resp = await _delete(app, "missing", confirm_name="doesntmatter")
        assert resp.status_code == 404  # type: ignore[attr-defined]
        pool.orchestrator.purge_project.assert_not_awaited()

    async def test_a_project_gone_between_the_check_and_the_mark_is_404(self) -> None:
        app, _ = _make_app(
            project=_ProtoProject(id="p-1", name="alpha"),
            purge_exc=GRPCError(GRPCStatus.NOT_FOUND, "project not found: p-1"),
        )
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 404  # type: ignore[attr-defined]

    async def test_a_clear_under_way_is_a_conflict_in_the_server_s_words(self) -> None:
        said = "the project is being cleared; wait for the clear to finish or fail"
        app, _ = _make_app(
            project=_ProtoProject(id="p-1", name="alpha"),
            purge_exc=GRPCError(GRPCStatus.FAILED_PRECONDITION, said),
        )
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 409  # type: ignore[attr-defined]
        assert resp.json()["detail"] == said  # type: ignore[attr-defined]

    async def test_an_unreachable_orchestrator_is_503(self) -> None:
        app, _ = _make_app(
            project=_ProtoProject(id="p-1", name="alpha"),
            purge_exc=GRPCError(GRPCStatus.UNAVAILABLE, "orchestrator is restarting"),
        )
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 503  # type: ignore[attr-defined]

    async def test_a_server_fault_is_500_never_a_retried_502(self) -> None:
        app, _ = _make_app(
            project=_ProtoProject(id="p-1", name="alpha"),
            purge_exc=GRPCError(GRPCStatus.INTERNAL, "temporal refused the start"),
        )
        resp = await _delete(app, confirm_name="alpha")
        assert resp.status_code == 500  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# 5. Audit log                                                                #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestAuditLog:
    async def test_logs_who_asked_for_what(self, caplog: pytest.LogCaptureFixture) -> None:
        app, _ = _make_app(
            project=_ProtoProject(id="p-audit", name="audited"), user_id="alice-uuid",
        )
        # WARNING: the api-gateway root logger drops INFO under uvicorn.
        with caplog.at_level(logging.WARNING, logger="api_gateway.routes.projects"):
            resp = await _delete(app, "p-audit", confirm_name="audited")
        assert resp.status_code == 202  # type: ignore[attr-defined]

        audit_lines = [
            r.getMessage() for r in caplog.records
            if r.getMessage().startswith("Project deletion requested:")
        ]
        assert len(audit_lines) == 1, f"want one audit line, got {audit_lines}"
        line = audit_lines[0]
        assert "id=p-audit" in line
        assert "name=audited" in line
        assert "by_user=alice-uuid" in line
        assert "workflow=project-purge-delete-p-1" in line

    async def test_a_refused_deletion_writes_no_request_line(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        app, _ = _make_app(
            project=_ProtoProject(id="p-1", name="alpha"),
            purge_exc=GRPCError(GRPCStatus.FAILED_PRECONDITION, "being cleared"),
        )
        with caplog.at_level(logging.WARNING, logger="api_gateway.routes.projects"):
            await _delete(app, confirm_name="alpha")
        assert not [
            r for r in caplog.records if r.getMessage().startswith("Project deletion requested:")
        ]
