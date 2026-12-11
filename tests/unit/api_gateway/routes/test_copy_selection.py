"""Copy-selection routes: validation + cross-project RBAC + response wiring.

The routes span two projects — source in the path, target in the body — and
a conditionally-present set of kinds, so they self-gate in the handler:
``view`` on the source for every kind copied, and ``view`` (preview) or ``edit``
(copy) on the target. These tests pin that gating, the fast local
validation (self-copy / empty selection → 400), and the response mapping —
the preview answered in the call, the copy answered 202 with its run (ADR-215).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    CopyConflictItem,
    CopyProjectSelectionPreview,
    KnowledgeImportRun,
    KnowledgeImportRunState,
)
from api_gateway.authz_cache import permission_cache
from api_gateway.routes import copy_selection
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

SRC = "p1"
TGT = "p2"


@dataclass
class _Project:
    id: str = "p1"
    owner_id: str = "owner-x"  # never the caller → owner bypass off
    company_id: str = "co-1"  # same as the caller → cross-company 404 off


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _make_app(
    *, preview: CopyProjectSelectionPreview | None = None, run: KnowledgeImportRun | None = None,
    role: str = "user",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    # GetProject answers with the project it was ASKED for — the gate reads the id off that
    # row, so a fake answering every id with one project would let the target pass as the source.
    pool.state.get_project = AsyncMock(
        side_effect=lambda req: _GetProjectResp(replace(_Project(), id=req.id)),
    )
    if preview is not None:
        pool.rag.preview_project_selection_copy = AsyncMock(return_value=preview)
    if run is not None:
        pool.rag.copy_project_selection = AsyncMock(return_value=run)
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(copy_selection.router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _url(source: str = SRC, *, preview: bool = False) -> str:
    return f"/api/v1/projects/{source}/copy-selection" + ("/preview" if preview else "")


# ---------------------------------------------------------------------------
# Fast local validation (before any authz)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_self_copy_rejected_400(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                _url(SRC),
                json={"target_project_id": SRC, "convention_fqns": ["p1::convention/a"]},
            )
        assert resp.status_code == 400
        assert "itself" in resp.text

    async def test_empty_selection_rejected_400(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                _url(),
                json={"target_project_id": TGT},
            )
        assert resp.status_code == 400
        assert "empty" in resp.text.lower()


# ---------------------------------------------------------------------------
# RBAC gating
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestRbac:
    async def test_source_view_gate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """First check is view on the SOURCE for the copied kind."""
        calls: list[dict[str, Any]] = []

        async def _deny(_pool: object, **kwargs: Any) -> bool:
            calls.append(kwargs)
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                _url(preview=True),
                json={"target_project_id": TGT, "convention_fqns": ["p1::convention/a"]},
            )
        assert resp.status_code == 403
        assert calls[0]["feature"] == "conventions"
        assert calls[0]["action"] == "view"
        assert calls[0]["scope_id"] == SRC

    async def test_target_edit_gate_on_execute(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Execute requires edit on the TARGET (source view passes first)."""
        calls: list[dict[str, Any]] = []

        async def _check(_pool: object, **kwargs: Any) -> bool:
            calls.append(kwargs)
            return kwargs["scope_id"] == SRC  # allow source, deny target

        monkeypatch.setattr(permission_cache, "check", _check)
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                _url(),
                json={"target_project_id": TGT, "convention_fqns": ["p1::convention/a"]},
            )
        assert resp.status_code == 403
        target_calls = [k for k in calls if k["scope_id"] == TGT]
        assert target_calls and target_calls[-1]["action"] == "edit"
        assert target_calls[-1]["feature"] == "conventions"

    async def test_target_view_gate_on_preview(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A preview needs only view on the target."""
        calls: list[dict[str, Any]] = []

        async def _check(_pool: object, **kwargs: Any) -> bool:
            calls.append(kwargs)
            return kwargs["scope_id"] == SRC

        monkeypatch.setattr(permission_cache, "check", _check)
        app, _ = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                _url(preview=True),
                json={"target_project_id": TGT, "knowledge_fqns": ["p1::knowledge/note/x"]},
            )
        assert resp.status_code == 403
        target_calls = [k for k in calls if k["scope_id"] == TGT]
        assert target_calls and target_calls[-1]["action"] == "view"
        assert target_calls[-1]["feature"] == "knowledge"


# ---------------------------------------------------------------------------
# Response wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestResponseWiring:
    async def test_the_preview_maps_conflicts_and_repositories(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The copy routes gate on project_feature:<kind>; grant those two and
        # nothing else, so a gate added here later cannot ride along.
        stub_permissions(
            monkeypatch,
            allow=[
                ("project_feature", "conventions"),
                ("project_feature", "knowledge"),
            ],
        )
        preview = CopyProjectSelectionPreview(
            conflicts=[
                CopyConflictItem(
                    source_fqn="p1::convention/a", kind="convention",
                    source_label="A", target_fqn="p2::convention/a",
                    existing_label="Existing A",
                ),
            ],
            own_copy_source_fqns=[],
            clean_source_fqns=["p1::convention/b"],
            repository_renames={"keycloak": "keycloak-bench"},
            unmapped_repositories=["docs"],
        )
        app, pool = _make_app(preview=preview)
        async with await _client(app) as c:
            resp = await c.post(
                _url(preview=True),
                json={
                    "target_project_id": TGT,
                    "convention_fqns": ["p1::convention/a", "p1::convention/b"],
                },
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["conflicts"][0]["source_label"] == "A"
        assert body["clean_source_fqns"] == ["p1::convention/b"]
        assert body["repository_renames"] == {"keycloak": "keycloak-bench"}
        assert body["unmapped_repositories"] == ["docs"]
        # The source id came from the path, target from the body.
        sent = pool.rag.preview_project_selection_copy.call_args.args[0]
        assert sent.source_project_id == SRC
        assert sent.target_project_id == TGT

    async def test_the_copy_answers_its_run(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The copy routes gate on project_feature:<kind>; grant those two and
        # nothing else, so a gate added here later cannot ride along.
        stub_permissions(
            monkeypatch,
            allow=[
                ("project_feature", "conventions"),
                ("project_feature", "knowledge"),
            ],
        )
        run = KnowledgeImportRun(
            run_id="run-7", state=KnowledgeImportRunState.RUNNING, kind="copy", phase="queued",
        )
        app, pool = _make_app(run=run)
        async with await _client(app) as c:
            resp = await c.post(
                _url(),
                json={
                    "target_project_id": TGT,
                    "convention_fqns": ["p1::convention/a"],
                    "overwrite_source_fqns": ["p1::convention/a"],
                },
            )
        assert resp.status_code == 202
        body = resp.json()
        assert (body["run_id"], body["state"], body["kind"]) == ("run-7", "RUNNING", "copy")
        sent = pool.rag.copy_project_selection.call_args.args[0]
        assert sent.overwrite_source_fqns == ["p1::convention/a"]
        assert sent.caller_user_id == "caller-1"


def test_every_preview_field_rag_service_sends_is_declared() -> None:
    """Derived from the proto: a field added to `CopyProjectSelectionPreview` and not to the
    response model would be dropped by pydantic on its way to the dialog."""
    from dataclasses import fields as proto_fields

    from api_gateway.schemas.copy_selection import CopySelectionPreviewResponse

    sent = {f.name for f in proto_fields(CopyProjectSelectionPreview)}
    assert sent <= set(CopySelectionPreviewResponse.model_fields), sorted(
        sent - set(CopySelectionPreviewResponse.model_fields),
    )
