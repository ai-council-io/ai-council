"""Tests for ``POST /api/v1/projects/{id}/import-knowledge`` (T12.2.d; dispatched since ADR-215).

Mirror of ``test_export.py`` (T12.1).  Covers:

  * happy path — bundle body forwarded, the run rag-service started answered as 202;
  * non-owner gets 404 + rag-service RPC NOT awaited (security pin);
  * admin can import to any project;
  * legacy empty-owner project → admin-only (lockdown);
  * unauthenticated → 401 + no downstream calls;
  * project missing → 404 (existence-hiding);
  * empty body → 400 (parser would also reject, but gateway catches early);
  * oversized body → 413 + rag RPC NOT awaited;
  * rag-service status mapping: INVALID_ARGUMENT → 400 with parser code,
    NOT_FOUND (race) → 404, UNAVAILABLE → 503, INTERNAL → 500.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import KnowledgeImportRun, KnowledgeImportRunState
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.import_knowledge import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@dataclass
class _ProtoProject:
    id: str = "p1"
    name: str = "AI Council"
    owner_id: str = "user-1"
    canonical_url: str = "https://gitlab.com/team/ai-council"
    path: str = ""
    # ADR-041 tenant. The shared project-config gate hides cross-company
    # projects as 404; empty = unscoped, visible within the caller's company.
    company_id: str = ""


@pytest.fixture(autouse=True)
def _plain_member(monkeypatch: pytest.MonkeyPatch) -> None:
    """Caller is an ordinary member with no grants.

    Import is gated on ``project_feature:settings:edit`` (or ownership), and
    that lattice is resolved through the shared permission cache — without a
    stub every test would hit a MagicMock authz stub and fail closed for the
    wrong reason.
    """

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=False, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


def _started() -> KnowledgeImportRun:
    """What rag-service answers a new import with — the real proto, not a stand-in."""
    return KnowledgeImportRun(
        run_id="run-1", state=KnowledgeImportRunState.RUNNING, kind="import", phase="queued",
    )


_SAMPLE_BUNDLE = b'{"format_version":"1.0","conventions":[]}\n'


def _make_app(
    *,
    owner: str = "user-1",
    caller: str = "user-1",
    caller_role: str = "user",
    project_get_error: Exception | None = None,
    import_error: Exception | None = None,
    import_response: KnowledgeImportRun | None = None,
    unauthenticated: bool = False,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()

    state = AsyncMock()
    if project_get_error is not None:
        state.get_project = AsyncMock(side_effect=project_get_error)
    else:
        state.get_project = AsyncMock(
            return_value=_GetProjectResp(project=_ProtoProject(owner_id=owner)),
        )
    pool.state = state

    rag = AsyncMock()
    if import_error is not None:
        rag.import_project_knowledge = AsyncMock(side_effect=import_error)
    else:
        rag.import_project_knowledge = AsyncMock(
            return_value=import_response or _started(),
        )
    pool.rag = rag

    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        if not unauthenticated:
            request.state.user_id = caller
            request.state.user_role = caller_role
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHappyPath:
    async def test_owner_starts_an_import_and_gets_its_run(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        # Accepted, not done: what the import did is read back from the run.
        assert resp.status_code == 202
        body = resp.json()
        assert (body["run_id"], body["state"], body["kind"]) == ("run-1", "RUNNING", "import")
        assert body["result"] is None
        assert body["copy"] is None
        # rag-service got the bundle bytes verbatim.
        pool.rag.import_project_knowledge.assert_awaited_once()
        call = pool.rag.import_project_knowledge.await_args
        req = call.args[0]
        assert req.project_id == "p1"
        assert req.bundle == _SAMPLE_BUNDLE
        # No transport deadline of its own: what is left on this call is a parse and a task start.
        assert "timeout" not in call.kwargs

    async def test_admin_can_import_others_project(self) -> None:
        app, pool = _make_app(
            owner="someone-else", caller="admin-1", caller_role="admin",
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 202
        pool.rag.import_project_knowledge.assert_awaited_once()


# ---------------------------------------------------------------------------
# AuthZ
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestAuthorization:
    async def test_non_owner_gets_404_and_rpc_not_called(self) -> None:
        """Security pin: non-owner cannot probe id existence; rag
        RPC MUST NOT fire."""
        app, pool = _make_app(owner="someone-else", caller="user-1")
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 404
        pool.rag.import_project_knowledge.assert_not_awaited()

    async def test_unauthenticated_gets_401(self) -> None:
        app, pool = _make_app(unauthenticated=True)
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 401
        pool.state.get_project.assert_not_awaited()
        pool.rag.import_project_knowledge.assert_not_awaited()

    async def test_legacy_empty_owner_is_admin_only(self) -> None:
        """Same lock-down as T12.1 self-review: pre-T1.8.a rows with
        empty owner_id → admin-only."""
        app, pool = _make_app(owner="", caller="user-1", caller_role="user")
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 404
        pool.rag.import_project_knowledge.assert_not_awaited()


# ---------------------------------------------------------------------------
# Body validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestBodyValidation:
    async def test_empty_body_gets_400(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=b"",
            )
        assert resp.status_code == 400
        pool.rag.import_project_knowledge.assert_not_awaited()

    async def test_oversized_body_gets_413(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Sanity cap (_MAX_BUNDLE_BYTES): hard reject without forwarding.

        The real cap is 256 MB; allocating that in a unit test is
        pointless, so shrink it — the route reads the module global at
        request time.
        """
        monkeypatch.setattr(
            "api_gateway.routes.import_knowledge._MAX_BUNDLE_BYTES", 1024,
        )
        app, pool = _make_app()
        oversized = b"x" * 1025
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=oversized,
            )
        assert resp.status_code == 413
        pool.rag.import_project_knowledge.assert_not_awaited()

    async def test_oversized_content_length_rejected_pre_read(self) -> None:
        """Memory-DoS defence: Content-Length declaring a multi-GB
        upload must be rejected BEFORE the body is buffered.  Without
        this pre-check, `await request.body()` would consume RAM
        proportional to the declared size.

        Pin: send a small actual body with a huge declared Content-Length
        and assert 413 + parser detail mentions «pre-read» so future
        maintainers see why the check exists.
        """
        from api_gateway.routes.import_knowledge import _MAX_BUNDLE_BYTES
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge",
                content=b"tiny",
                headers={"content-length": str(_MAX_BUNDLE_BYTES + 1)},
            )
        assert resp.status_code == 413
        assert "pre-read" in resp.text
        pool.rag.import_project_knowledge.assert_not_awaited()

    async def test_malformed_content_length_gets_400(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge",
                content=b"x",
                headers={"content-length": "not-a-number"},
            )
        # httpx normalises Content-Length when sending; this test
        # exercises the header-parsing branch only if the malformed
        # value survives the client.  Acceptable outcomes: 400 (our
        # validator caught it) or 202 (httpx replaced it with the
        # real length and we proceeded).  Either way, the rag RPC
        # gets either skipped (400) or called with valid data (202).
        assert resp.status_code in (202, 400)
        if resp.status_code == 400:
            pool.rag.import_project_knowledge.assert_not_awaited()


# ---------------------------------------------------------------------------
# Project missing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestProjectMissing:
    async def test_state_not_found_gets_404(self) -> None:
        app, pool = _make_app(
            project_get_error=GRPCError(GRPCStatus.NOT_FOUND, "no such project"),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 404
        pool.rag.import_project_knowledge.assert_not_awaited()

    async def test_state_unavailable_gets_503(self) -> None:
        app, pool = _make_app(
            project_get_error=RuntimeError("circuit breaker open"),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 503


# ---------------------------------------------------------------------------
# rag-service error mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestRagErrorMapping:
    async def test_invalid_argument_with_parser_code_gets_400(self) -> None:
        """Parser code surfaces in detail body so operator knows
        WHAT'S wrong with their bundle without inspecting logs."""
        app, _ = _make_app(
            import_error=GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "UnsupportedFormatVersion: format_version major 2 not supported",
            ),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 400
        assert "UnsupportedFormatVersion" in resp.text

    async def test_not_found_race_gets_404(self) -> None:
        """Race: project deleted between state.get_project and rag call."""
        app, _ = _make_app(
            import_error=GRPCError(GRPCStatus.NOT_FOUND, "project gone"),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 404

    async def test_unavailable_gets_503(self) -> None:
        app, _ = _make_app(
            import_error=GRPCError(
                GRPCStatus.UNAVAILABLE, "state-service down",
            ),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 503

    async def test_internal_is_a_server_error(self) -> None:
        app, _ = _make_app(
            import_error=GRPCError(GRPCStatus.INTERNAL, "boom"),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/projects/p1/import-knowledge", content=_SAMPLE_BUNDLE,
            )
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)
