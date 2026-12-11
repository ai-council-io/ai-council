"""A hook that says "nothing changed" must not start a full analysis of the project.

## The defect (production, 2026-09-17)

`big-crm` ran 21 analyses in a day. Thirteen came from one hook client, and the hook's own
words for them were `changed_files: []`: the JSON array is rendered by `hook_json_string_array`,
which hands back `[]` when `jq` and the interpreter fallback both fail — measured on production,
where jq had been removed by a deferred system upgrade.

The route decided what the request MEANT by TRUTHINESS:

    if body.changed_files and not settings.auto_reanalysis_enabled:   # ignore the hook

so an empty list fell through as "no changed_files at all", which the same route's own comment
defines as *a manual/UI full analysis*. A hook saying "nothing to do" was read as a person asking
for everything — on every Stop event with uncommitted changes.

## What decides it now

Presence, not truthiness: `"changed_files" in body.model_fields_set`. Only a client that SENT the
field is a hook request, and an empty one is answered `ignored` — the same benign 202 the
kill-switch returns, because a fire-and-forget hook must not be handed an error either.

The MCP tool and the UI send no `changed_files` key at all (`gateway_client.start_analysis` posts
`project_id` and `layers`), so a full analysis started by a person is untouched — which the
control below asserts rather than assumes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.config import settings
from api_gateway.routes.analysis import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient, Response


@dataclass
class _Project:
    id: str = "p1"
    owner_id: str = "owner-x"
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _make_app() -> tuple[FastAPI, MagicMock]:
    orchestrator = MagicMock()
    orchestrator.start_analysis = AsyncMock(
        return_value=SimpleNamespace(job_id="job-123", workflow_id="wf-1"),
    )
    pool = MagicMock()
    pool.orchestrator = orchestrator
    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(return_value=_GetProjectResp())
    app = FastAPI()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = "admin"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, orchestrator


async def _post(app: FastAPI, body: dict) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        return await client.post("/api/v1/analysis", json=body)


@pytest.mark.asyncio
class TestAnEmptyChangeSet:
    async def test_a_hook_request_with_no_changed_files_starts_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", True)
        app, orchestrator = _make_app()

        resp = await _post(app, {
            "project_id": "p1",
            "layers": ["L4", "L5"],
            "changed_files": [],
        })

        assert resp.status_code == 202, "a fire-and-forget hook must not be handed an error"
        body = resp.json()
        assert body["status"] == "ignored"
        assert body["job_id"] == ""
        assert "no changed files" in body["message"]
        orchestrator.start_analysis.assert_not_awaited()

    async def test_a_request_that_names_no_change_set_is_still_a_full_analysis(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control. The MCP tool and the UI omit the key entirely, and that is a person
        asking for everything — the case the empty list was wrongly collapsed into."""
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", True)
        app, orchestrator = _make_app()

        resp = await _post(app, {"project_id": "p1"})

        assert resp.json()["job_id"] == "job-123"
        orchestrator.start_analysis.assert_awaited_once()

    async def test_a_hook_request_with_files_still_runs_incrementally(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", True)
        app, orchestrator = _make_app()

        resp = await _post(app, {"project_id": "p1", "changed_files": ["a.py"]})

        assert resp.json()["job_id"] == "job-123"
        orchestrator.start_analysis.assert_awaited_once()
        assert list(orchestrator.start_analysis.await_args.args[0].changed_files) == ["a.py"]

    async def test_an_empty_change_set_is_ignored_with_the_switch_off_too(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both reasons to ignore hold at once; the answer must not depend on which is read
        first, and it must never become a full analysis."""
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", False)
        app, orchestrator = _make_app()

        resp = await _post(app, {"project_id": "p1", "changed_files": []})

        assert resp.json()["status"] == "ignored"
        orchestrator.start_analysis.assert_not_awaited()
