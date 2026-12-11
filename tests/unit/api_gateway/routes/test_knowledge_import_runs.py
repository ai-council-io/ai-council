"""`GET /api/v1/projects/{id}/knowledge-import-runs/{run_id}` — a dispatched import or copy read back (ADR-215).

The poll gates on the grant that could have started THIS run's kind: `settings:edit` for an import,
`edit` on conventions or knowledge for a copy. The run is the real proto rag-service answers with,
and every field of its result must reach the JSON — derived from the proto, not listed here.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    CopyProjectSelectionResult,
    ImportProjectKnowledgeResult,
    KnowledgeImportRun,
    KnowledgeImportRunState,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import knowledge_import_runs
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

PID = "11111111-2222-3333-4444-555555555555"


@dataclass
class _Project:
    id: str = PID
    owner_id: str = "owner-x"  # never the caller → owner bypass off
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _make_app(run: KnowledgeImportRun) -> tuple[FastAPI, MagicMock]:
    # The app-wide dependencies production runs (the UUID path guard among them): a run id is not a
    # UUID, and a guard that read it as one would 404 every poll.
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.state.get_project = AsyncMock(side_effect=lambda req: _GetProjectResp(replace(_Project(), id=req.id)))
    pool.rag.get_knowledge_import_run = AsyncMock(return_value=run)
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(knowledge_import_runs.router)
    return app, pool


async def _get(app: FastAPI, run_id: str = "r1") -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(f"/api/v1/projects/{PID}/knowledge-import-runs/{run_id}")


def _distinct(cls: type) -> Any:
    """An instance whose every field carries a value of its own, so a field copied into the wrong
    key — or dropped — shows."""
    values: dict[str, Any] = {}
    for i, f in enumerate(fields(cls), start=1):
        if f.name == "repository_renames":
            values[f.name] = {"keycloak": "keycloak-bench"}
        elif f.name == "unmapped_repositories":
            values[f.name] = ["docs"]
        elif f.name == "repositories_named":
            values[f.name] = True
        else:
            values[f.name] = i
    return cls(**values)


def _completed(kind: str) -> KnowledgeImportRun:
    return KnowledgeImportRun(
        run_id="r1", state=KnowledgeImportRunState.COMPLETED, kind=kind, phase="done",
        entries_done=3, entries_total=3, result=_distinct(ImportProjectKnowledgeResult),
        copy=_distinct(CopyProjectSelectionResult) if kind == "copy" else None,
    )


@pytest.mark.asyncio
async def test_a_completed_import_reaches_the_reader_field_by_field(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "settings")])
    run = _completed("import")
    app, pool = _make_app(run)
    resp = await _get(app)
    assert resp.status_code == 200
    body = resp.json()
    assert (body["state"], body["kind"], body["entries_done"], body["entries_total"]) == ("COMPLETED", "import", 3, 3)
    assert body["copy"] is None
    assert run.result is not None
    for f in fields(run.result):
        assert body["result"][f.name] == getattr(run.result, f.name), f.name
    sent = pool.rag.get_knowledge_import_run.call_args.args[0]
    assert (sent.project_id, sent.run_id) == (PID, "r1")


@pytest.mark.asyncio
async def test_a_completed_copy_carries_its_own_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    run = _completed("copy")
    app, _ = _make_app(run)
    body = (await _get(app)).json()
    assert run.copy is not None
    for f in fields(run.copy):
        assert body["copy"][f.name] == getattr(run.copy, f.name), f.name


@pytest.mark.asyncio
async def test_a_failed_run_names_its_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "settings")])
    app, _ = _make_app(KnowledgeImportRun(
        run_id="r1", state=KnowledgeImportRunState.FAILED, kind="import", phase="importing",
        entries_done=1640, entries_total=3361,
        failure_reason="the knowledge import did not complete: graph.ImportKnowledge('x') failed: down",
    ))
    body = (await _get(app)).json()
    assert body["state"] == "FAILED"
    assert body["failure_reason"].endswith("failed: down")
    assert body["result"] is None
    assert (body["entries_done"], body["entries_total"]) == (1640, 3361)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "granted", "status"),
    [
        ("import", "settings", 200),
        ("import", "knowledge", 404),  # could have started a copy, not this import
        ("copy", "conventions", 200),
        ("copy", "knowledge", 200),
        ("copy", "settings", 404),
        ("", "knowledge", 200),  # UNKNOWN: no kind, no data — anyone who could start either
        ("", "code", 404),
    ],
)
async def test_the_poll_asks_for_the_grant_that_starts_this_kind(
    monkeypatch: pytest.MonkeyPatch, kind: str, granted: str, status: int,
) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", granted)])
    state = KnowledgeImportRunState.UNKNOWN if not kind else KnowledgeImportRunState.RUNNING
    app, _ = _make_app(KnowledgeImportRun(run_id="r1" if kind else "", state=state, kind=kind))
    resp = await _get(app)
    assert resp.status_code == status
    if status == 200:
        assert resp.json()["state"] == state.name
