"""The stand's auto-reanalysis switch covers BOTH roads a hook takes into analysis.

`AI_COUNCIL_AUTO_REANALYSIS_ENABLED` (off by default) used to ignore only the Stop hook's L4-L10 batch
(`test_analysis_reanalysis_switch.py`). The per-file road — `reanalyze.sh` on every Write/Edit, POST
`/projects/{id}/reanalyze-file` — reached analysis-worker whatever the switch said. The owner decided on
2026-10-30 that it is off everywhere: measured on the keycloak bench copy, a per-file pass re-read the
stand's own copy of the file (the agent's edit lives on the agent's machine), rebuilt the file's nodes from
the same text and dropped every inbound edge — 2 029 CALLS and 317 ticket links
(`knowledge/note/3d1c59002e2648268485abf0cfba5312`).

The ignored answer carries the batch's own words, so one reader — the smoke legs, `docs/troubleshooting.md`
§ 21.1 — reads both roads.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from api_gateway.config import settings
from api_gateway.routes import reanalyze as reanalyze_route
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

_SWITCHED_OFF = {"status": "ignored", "message": "auto-reanalysis disabled"}


class _Worker:
    """analysis-worker's /reanalyze, recording what reached it."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []

    def client_class(self) -> type:
        worker = self

        class _Client:
            async def __aenter__(self) -> _Client:
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def post(self, url: str, json: dict[str, Any], timeout: float) -> httpx.Response:  # noqa: ASYNC109 — the route's own signature
                worker.posts.append({"url": url, **json})
                return httpx.Response(202, json={"status": "accepted"}, request=httpx.Request("POST", url))

        return _Client


async def _post(worker: _Worker, monkeypatch: pytest.MonkeyPatch, *, switch: bool) -> Response:
    monkeypatch.setattr(settings, "auto_reanalysis_enabled", switch)
    monkeypatch.setattr(reanalyze_route.httpx, "AsyncClient", worker.client_class())
    app = FastAPI()
    app.include_router(reanalyze_route.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        return await client.post("/api/v1/projects/p1/reanalyze-file", json={"file_path": "src/a.py"})


@pytest.mark.asyncio
class TestThePerFileRoad:
    async def test_switched_off_the_request_is_answered_ignored_and_never_reaches_the_worker(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        worker = _Worker()
        resp = await _post(worker, monkeypatch, switch=False)

        assert resp.status_code == 202, "a fire-and-forget hook must not see an error for a decision"
        assert resp.json() == _SWITCHED_OFF
        assert worker.posts == []

    async def test_switched_on_the_request_reaches_the_worker(self, monkeypatch: pytest.MonkeyPatch) -> None:
        worker = _Worker()
        resp = await _post(worker, monkeypatch, switch=True)

        assert resp.status_code == 202
        assert resp.json()["status"] == "accepted"
        assert [(p["project_id"], p["file_path"]) for p in worker.posts] == [("p1", "src/a.py")]
