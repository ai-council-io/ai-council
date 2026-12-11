"""Tests for ``GET /api/v1/projects/{id}/export-knowledge`` (T12.1).

Covers:

  * happy path returns the rag-service bundle bytes verbatim + correct
    Content-Disposition + counts header;
  * non-owner gets 404 (existence-hiding) — rag-service RPC NOT called;
  * admin can export any project regardless of ownership;
  * project missing → 404 (same status as non-owner so probing fails);
  * unauthenticated → 401;
  * rag-service NOT_FOUND (race: project deleted mid-flight) → 404;
  * rag-service UNAVAILABLE → 503;
  * rag-service INVALID_ARGUMENT → 400.

The downstream-RPC-not-called assertion is the security invariant
(same shape as T10.4.followup-d's task-ownership audit).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.export import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Minimal protos (just the fields the endpoint actually reads).
# ---------------------------------------------------------------------------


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

    Export is gated on ``project_feature:settings:edit`` (or ownership), which
    resolves through the shared permission cache — without a stub every test
    would hit a MagicMock authz client and fail closed for the wrong reason.
    """

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=False, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


@dataclass
class _ExportResp:
    bundle: bytes = b'{"format_version": "1.1", "conventions": []}\n'
    convention_count: int = 7
    knowledge_entry_count: int = 12
    #: What the export policy withheld, per reason. Empty by default because most
    #: exports discard nothing, and a zeroed reason would read as "we looked".
    dropped: dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Builder — assembles a FastAPI app with mocked grpc_pool + auth shim.
# ---------------------------------------------------------------------------


def _make_app(
    *,
    owner: str = "user-1",
    caller: str = "user-1",
    caller_role: str = "user",
    project_get_error: Exception | None = None,
    export_error: Exception | None = None,
    export_response: _ExportResp | None = None,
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
    if export_error is not None:
        rag.export_project_knowledge = AsyncMock(side_effect=export_error)
    else:
        rag.export_project_knowledge = AsyncMock(
            return_value=export_response or _ExportResp(),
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
    async def test_owner_gets_bundle_bytes(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 200
        # Bytes verbatim — no JSON re-serialisation.
        assert resp.content == b'{"format_version": "1.1", "conventions": []}\n'
        assert resp.headers["content-type"].startswith("application/json")
        cd = resp.headers["content-disposition"]
        assert cd.startswith("attachment; filename=")
        assert "ai-council-knowledge" in cd
        assert resp.headers["x-ai-council-convention-count"] == "7"
        assert resp.headers["x-ai-council-knowledge-count"] == "12"
        pool.rag.export_project_knowledge.assert_awaited_once()

    async def test_admin_can_export_others_project(self) -> None:
        app, pool = _make_app(
            owner="someone-else", caller="admin-1", caller_role="admin",
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 200
        pool.rag.export_project_knowledge.assert_awaited_once()


# ---------------------------------------------------------------------------
# AuthZ
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestAuthorization:
    async def test_non_owner_gets_404_and_rpc_not_called(self) -> None:
        """Existence hiding: non-owner cannot probe whether the
        project id exists.  Same 404 the missing-project path returns.
        rag-service RPC MUST NOT be awaited (security invariant)."""
        app, pool = _make_app(owner="someone-else", caller="user-1")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 404
        pool.rag.export_project_knowledge.assert_not_awaited()

    async def test_unauthenticated_gets_401(self) -> None:
        app, pool = _make_app(unauthenticated=True)
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 401
        # Project lookup should not even happen — auth gate fires first.
        pool.state.get_project.assert_not_awaited()
        pool.rag.export_project_knowledge.assert_not_awaited()

    async def test_legacy_empty_owner_is_admin_only(self) -> None:
        """Self-review pin: pre-T1.8.a rows have ``owner_id = ""``.
        The original ownership check (``if owner_id and owner_id !=
        user_id``) silently allowed ANY authenticated user to export
        legacy projects — same vuln-class T10.4.followup-d caught for
        tasks.  Lock-down: empty owner_id ⇒ admin-only.
        """
        # Non-admin gets 404 — legacy projects are admin-only.
        app, pool = _make_app(owner="", caller="user-1", caller_role="user")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 404
        pool.rag.export_project_knowledge.assert_not_awaited()

    async def test_admin_can_export_legacy_empty_owner_project(self) -> None:
        app, pool = _make_app(owner="", caller="admin-1", caller_role="admin")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 200
        pool.rag.export_project_knowledge.assert_awaited_once()


# ---------------------------------------------------------------------------
# Filename injection — adversarial project names
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFilenameSafety:
    async def test_filename_strips_header_breakers(self) -> None:
        """Self-review pin: project name flows into the
        ``Content-Disposition`` header.  Quotes, CRLF, and shell-meta
        characters MUST be sanitised so a malicious project name can't
        inject extra headers or break the response.
        """
        from api_gateway.routes.export import knowledge_bundle_filename

        # CRLF + quote — must NOT appear verbatim in the result.
        f1 = knowledge_bundle_filename('evil"; rm -rf /\r\n', "deadbeef-1234")
        assert '"' not in f1
        assert "\r" not in f1
        assert "\n" not in f1
        assert ";" not in f1
        assert " " not in f1

        # All-non-ASCII name → falls back to "project" sentinel.
        f2 = knowledge_bundle_filename("中文", "deadbeef-1234")
        assert f2.startswith("ai-council-knowledge-project-")

        # Normal case still produces a readable filename.
        f3 = knowledge_bundle_filename("My Project", "deadbeef-1234")
        assert "My-Project" in f3
        assert f3.endswith(".json")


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
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 404
        pool.rag.export_project_knowledge.assert_not_awaited()

    async def test_state_unavailable_gets_503(self) -> None:
        app, pool = _make_app(
            project_get_error=RuntimeError("circuit breaker open"),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 503
        pool.rag.export_project_knowledge.assert_not_awaited()


# ---------------------------------------------------------------------------
# rag-service error mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestRagErrorMapping:
    async def test_rag_not_found_gets_404(self) -> None:
        """Race condition: project deleted between state.get_project
        and rag.export.  Uniform 404 — operator can retry from a
        fresh project list."""
        app, _ = _make_app(
            export_error=GRPCError(GRPCStatus.NOT_FOUND, "project deleted"),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 404

    async def test_rag_invalid_argument_gets_400(self) -> None:
        app, _ = _make_app(
            export_error=GRPCError(GRPCStatus.INVALID_ARGUMENT, "bad project_id"),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 400
        assert "bad project_id" in resp.text

    async def test_rag_unavailable_gets_503(self) -> None:
        app, _ = _make_app(
            export_error=GRPCError(GRPCStatus.UNAVAILABLE, "graph-service down"),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 503
        assert "graph-service" in resp.text

    async def test_rag_internal_is_a_server_error(self) -> None:
        app, _ = _make_app(
            export_error=GRPCError(GRPCStatus.INTERNAL, "boom"),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)


@pytest.mark.asyncio
class TestWithheldCounts:
    """What the export left out reaches the operator, next to what it kept.

    A portable bundle deliberately omits deleted entries and knowledge that only
    lives on unlanded branch work. Reporting the kept counts alone lets the file
    be read as a complete copy of the project.
    """

    async def test_the_header_names_each_reason_and_its_count(self) -> None:
        app, _pool = _make_app(
            export_response=_ExportResp(
                dropped={
                    "knowledge_on_unlanded_branch": 5,
                    "convention_deleted_by_operator": 2,
                },
            ),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 200
        # Sorted, so the header is stable across runs and diffable in a log.
        assert resp.headers["x-ai-council-withheld"] == (
            "convention_deleted_by_operator=2,knowledge_on_unlanded_branch=5"
        )

    async def test_the_header_says_none_rather_than_going_absent(self) -> None:
        """Control case, and the reason the header is unconditional.

        A missing header cannot be read: it means either "nothing was withheld"
        or "this gateway has no such header", and the client cannot tell which.
        One word removes the ambiguity — the same reason an empty curation report
        still lists every axis.
        """
        app, _pool = _make_app(export_response=_ExportResp())
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")
        assert resp.status_code == 200
        assert resp.headers["x-ai-council-withheld"] == "none"


# ---------------------------------------------------------------------------
# The all-drafts override (AF-123)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestTheAllDraftsOverride:
    """Handing over other people's private drafts is its own permission.

    The default export carries the caller's own drafts and nobody else's — the
    rule every read of knowledge already applies. The override exists for one
    case (a project moving between installations, where withholding them would
    silently drop everybody's notebooks) and is therefore gated apart from
    "may export at all", declared in the response, and recorded downstream.
    """

    async def test_the_flag_is_off_unless_asked_for(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/p1/export-knowledge")

        assert resp.status_code == 200
        req = pool.rag.export_project_knowledge.await_args.args[0]
        assert req.include_all_drafts is False
        assert req.caller_user_id == "user-1"
        assert resp.headers["x-ai-council-all-drafts"] == "false"

    async def test_an_owner_may_take_every_draft(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get(
                "/api/v1/projects/p1/export-knowledge?include_all_drafts=true",
            )

        assert resp.status_code == 200
        assert pool.rag.export_project_knowledge.await_args.args[0].include_all_drafts
        # Stated, not inferred: whoever receives this file should not have to
        # open it to learn whose notes are inside.
        assert resp.headers["x-ai-council-all-drafts"] == "true"

    async def test_a_member_who_may_export_still_cannot_take_everyones(
        self,
    ) -> None:
        """The control case, and the point of the whole gate: `settings:edit`
        says "may configure this project", not "may read private notes"."""
        app, pool = _make_app(owner="someone-else", caller="member-2")
        # Grant exactly the base export permission and nothing else.
        async def _eff(_pool: object, _uid: str, _cid: str):  # type: ignore[no-untyped-def]
            return EffectivePermissions(
                is_company_manager=False,
                grants=(
                    Grant("project_feature", "*", "settings", "edit", 1),
                ),
                access_enabled=True,
            )

        original = permission_cache.get_effective
        permission_cache.get_effective = _eff  # type: ignore[method-assign]
        try:
            async with await _client(app) as c:
                plain = await c.get("/api/v1/projects/p1/export-knowledge")
                wide = await c.get(
                    "/api/v1/projects/p1/export-knowledge?include_all_drafts=true",
                )
        finally:
            permission_cache.get_effective = original  # type: ignore[method-assign]

        assert plain.status_code == 200
        assert wide.status_code == 403
        # One export happened, not two — the refusal came BEFORE the RPC.
        assert pool.rag.export_project_knowledge.await_count == 1
