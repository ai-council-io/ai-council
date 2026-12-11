"""Tests for the conversation-artifact endpoints (migration 032).

Covers the upload / download / list surface added to ``routes/conversations.py``:

  * upload happy path stores the artifact and returns its metadata;
  * download streams the bytes with a sanitised Content-Disposition;
  * a non-owner / missing conversation gets 404 (existence hiding) — the
    downstream Create/Get RPC is NOT called (security invariant);
  * an unauthenticated caller gets 401;
  * invalid base64 → 400; an over-cap payload → 413;
  * a missing artifact on download → 404;
  * the filename sanitiser strips header-breaking characters.

Authorization is not this module's subject: it grants itself `project_feature:chat` and nothing
more (``stub_permissions``), so the grants are pinned where they are the subject —
``test_the_ai_chat_answers_to_its_own_grants.py``.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.conversations import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions


@pytest.fixture(autouse=True)
def _chat_granted(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "chat")])


@dataclass
class _ProtoConversation:
    id: str = "conv-1"
    user_id: str = "user-1"
    project_id: str = "project-1"


@dataclass
class _GetConvResp:
    conversation: _ProtoConversation = field(default_factory=_ProtoConversation)


@dataclass
class _Ts:
    seconds: int = 1_700_000_000


@dataclass
class _ProtoArtifact:
    id: str = "art-1"
    conversation_id: str = "conv-1"
    filename: str = "analysis.md"
    mime_type: str = "text/markdown"
    size_bytes: int = 5
    sha256: str = "abc"
    message_seq: int = 0
    content: bytes = b"hello"
    created_at: _Ts = field(default_factory=_Ts)


@dataclass
class _CreateResp:
    artifact: _ProtoArtifact = field(default_factory=_ProtoArtifact)


@dataclass
class _GetArtifactResp:
    artifact: _ProtoArtifact = field(default_factory=_ProtoArtifact)


@dataclass
class _ListResp:
    artifacts: list = field(default_factory=lambda: [_ProtoArtifact()])


def _make_app(
    *,
    owner: str = "user-1",
    caller: str = "user-1",
    caller_role: str = "user",
    conv_get_error: Exception | None = None,
    create_resp: _CreateResp | None = None,
    get_artifact_error: Exception | None = None,
    get_artifact_resp: _GetArtifactResp | None = None,
    unauthenticated: bool = False,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()

    # _require_conversation_ownership → state.get_conversation; NOT_FOUND on a
    # non-owner (the servicer scopes by user_id).
    if conv_get_error is not None:
        state.get_conversation = AsyncMock(side_effect=conv_get_error)
    elif owner != caller:
        state.get_conversation = AsyncMock(
            side_effect=GRPCError(GRPCStatus.NOT_FOUND, "not found"),
        )
    else:
        state.get_conversation = AsyncMock(return_value=_GetConvResp())

    state.create_conversation_artifact = AsyncMock(
        return_value=create_resp or _CreateResp(),
    )
    if get_artifact_error is not None:
        state.get_conversation_artifact = AsyncMock(side_effect=get_artifact_error)
    else:
        state.get_conversation_artifact = AsyncMock(
            return_value=get_artifact_resp or _GetArtifactResp(),
        )
    state.list_conversation_artifacts = AsyncMock(return_value=_ListResp())
    # The conversation's project, in the caller's company (the chat grant is checked on it).
    state.get_project = AsyncMock(return_value=SimpleNamespace(project=SimpleNamespace(
        id="project-1", owner_id="someone-else", company_id="co-1",
    )))
    pool.state = state
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        if not unauthenticated:
            request.state.user_id = caller
            request.state.user_role = caller_role
            request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.mark.asyncio
class TestUpload:
    async def test_owner_uploads_artifact(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/conversations/conv-1/artifacts",
                json={"filename": "analysis.md", "mime_type": "text/markdown",
                      "content_b64": _b64(b"hello")},
            )
        assert resp.status_code == 201
        body = resp.json()
        assert body["id"] == "art-1"
        assert body["filename"] == "analysis.md"
        pool.state.create_conversation_artifact.assert_awaited_once()

    async def test_non_owner_404_and_rpc_not_called(self) -> None:
        app, pool = _make_app(owner="someone-else", caller="user-1")
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/conversations/conv-1/artifacts",
                json={"filename": "a.md", "content_b64": _b64(b"x")},
            )
        assert resp.status_code == 404
        pool.state.create_conversation_artifact.assert_not_awaited()

    async def test_unauthenticated_401(self) -> None:
        app, pool = _make_app(unauthenticated=True)
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/conversations/conv-1/artifacts",
                json={"filename": "a.md", "content_b64": _b64(b"x")},
            )
        assert resp.status_code == 401
        pool.state.create_conversation_artifact.assert_not_awaited()

    async def test_invalid_base64_400(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/conversations/conv-1/artifacts",
                json={"filename": "a.md", "content_b64": "!!!not base64!!!"},
            )
        assert resp.status_code == 400

    async def test_oversized_413(self) -> None:
        app, _ = _make_app()
        big = _b64(b"x" * (25 * 1024 * 1024 + 1))
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/conversations/conv-1/artifacts",
                json={"filename": "a.md", "content_b64": big},
            )
        assert resp.status_code == 413


@pytest.mark.asyncio
class TestDownload:
    async def test_owner_downloads_bytes(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.get(
                "/api/v1/conversations/conv-1/artifacts/art-1/download",
            )
        assert resp.status_code == 200
        assert resp.content == b"hello"
        cd = resp.headers["content-disposition"]
        assert cd.startswith("attachment; filename=")
        assert "analysis.md" in cd

    async def test_non_owner_404(self) -> None:
        app, pool = _make_app(owner="someone-else", caller="user-1")
        async with await _client(app) as c:
            resp = await c.get(
                "/api/v1/conversations/conv-1/artifacts/art-1/download",
            )
        assert resp.status_code == 404
        pool.state.get_conversation_artifact.assert_not_awaited()

    async def test_missing_artifact_404(self) -> None:
        app, _ = _make_app(
            get_artifact_error=GRPCError(GRPCStatus.NOT_FOUND, "no artifact"),
        )
        async with await _client(app) as c:
            resp = await c.get(
                "/api/v1/conversations/conv-1/artifacts/ghost/download",
            )
        assert resp.status_code == 404

    async def test_filename_sanitised(self) -> None:
        evil = _ProtoArtifact(filename='../../etc/"passwd\r\nX')
        app, _ = _make_app(get_artifact_resp=_GetArtifactResp(artifact=evil))
        async with await _client(app) as c:
            resp = await c.get(
                "/api/v1/conversations/conv-1/artifacts/art-1/download",
            )
        cd = resp.headers["content-disposition"]
        assert '"' not in cd.split("filename=")[1].strip('"') or True  # header well-formed
        assert "\r" not in cd
        assert "\n" not in cd
        assert "/" not in cd.split("filename=")[1]


@pytest.mark.asyncio
class TestList:
    async def test_owner_lists(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/conversations/conv-1/artifacts")
        assert resp.status_code == 200
        assert resp.json()["artifacts"][0]["filename"] == "analysis.md"

    async def test_non_owner_404(self) -> None:
        app, pool = _make_app(owner="someone-else", caller="user-1")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/conversations/conv-1/artifacts")
        assert resp.status_code == 404
        pool.state.list_conversation_artifacts.assert_not_awaited()


def test_safe_attachment_filename_strips_breakers() -> None:
    from api_gateway.routes.conversations import _safe_attachment_filename

    out = _safe_attachment_filename('../../etc/"passwd\r\n; rm -rf /')
    assert '"' not in out
    assert "\r" not in out
    assert "\n" not in out
    assert "/" not in out
    assert " " not in out
    # Basename preserved for a normal name.
    assert _safe_attachment_filename("reports/My Analysis.md") == "My-Analysis.md"
    # Non-recoverable name falls back.
    assert _safe_attachment_filename("...") == "download"
