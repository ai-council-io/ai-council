"""The knowledge-provenance hook's files are a session WINDOW at every hop (2026-10-28).

The hook sends the files a writing session touched since its previous write. Stored as a citation,
they made the uncommitted-work mark claim that the entry describes work in those files
(`graph_service.domain.uncommitted.ABOUT_COLUMNS`): a note on branch visibility was marked as
written over two documents its session had edited for another task. The fix stores how the files
were obtained (`provenance_basis`), and this drives the seam with the real producer at each hop — the
real hook's request body, sent to the real gateway route, handed to the real servicer over a graph
double that records what the write stored.

WHAT TURNS THESE RED: the hook not naming the basis; the route dropping it, or defaulting a body
that does not name it to "cited"; the servicer reading an empty basis as a citation; the write not
storing what it was given.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, RecordKnowledgeProvenanceRequest
from fastapi import FastAPI, Request
from graph_service.domain.knowledge import provenance_links
from graph_service.domain.provenance import BASIS_CITED, BASIS_SESSION_WINDOW, PROVENANCE_BASIS
from httpx import ASGITransport, AsyncClient

from tests.council_hooks_program import program
from tests.waiting import wait_for_value_blocking

PID = "p1"
FQN = f"{PID}::knowledge/note/an-entry"


class _Stand(BaseHTTPRequestHandler):
    """Council as the hook meets it: the window's files, and a /provenance POST it records."""

    bodies: list[str]

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        self._answer({"cited_files": ["docs/review.md"]} if "/cited-files" in self.path else {})

    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path.endswith("/provenance"):
            self.bodies.append(body)
        self._answer({"recorded": True})

    def _answer(self, doc: dict[str, Any]) -> None:
        raw = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - http.server's signature
        return


def _hook_request_body(tmp_path: Path) -> dict[str, Any]:
    """Run the real hook program, beside a config as an install places it, against a stand that
    records what it was POSTed; return the body."""
    beside = tmp_path / "ai-council-bin" / "council-hooks"
    beside.parent.mkdir()
    shutil.copy2(program(), beside)
    project_id = str(uuid.uuid4())
    bodies: list[str] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Stand", (_Stand,), {"bodies": bodies}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    conventions = tmp_path / "ai-council-conventions"
    conventions.mkdir()
    (conventions / "config.json").write_text(
        json.dumps({"api_url": url, "projects": {"p": project_id}}), encoding="utf-8",
    )
    tree = tmp_path / "tree"
    tree.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        "HOME": str(home),
        "CLAUDE_PROJECT_DIR": str(tree),
        "AI_COUNCIL_PROJECT_NAME": "p",
        "AI_COUNCIL_URL": url,
        "AI_COUNCIL_API_TOKEN": "tok",
        "AI_COUNCIL_STATE_ROOT": str(tmp_path / "state"),
        "AI_COUNCIL_HOOK_LOG_FILE": str(tmp_path / "hooks.log"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
    }
    payload = {
        "hook_event_name": "PostToolUse", "session_id": f"window-{uuid.uuid4()}",
        "tool_name": "mcp__ai-council__store_knowledge",
        "tool_input": {"title": "t", "content": "c"},
        "tool_response": json.dumps({"result": '<knowledge_stored fqn="knowledge/note/an-entry">'}),
    }
    try:
        subprocess.run(  # noqa: S603
            [str(beside), "--agent", "claude-code", "knowledge-provenance"],
            input=json.dumps(payload), capture_output=True, text=True, env=env, check=False, timeout=60,
        )
        posted = wait_for_value_blocking(
            lambda: list(bodies), lambda seen: bool(seen),
            "the hook's POST to /provenance — the request is detached, and without it nothing below is asked",
        )
    finally:
        server.shutdown()
        server.server_close()
    return json.loads(posted[0])


def test_the_hook_names_its_files_a_session_window(tmp_path: Path) -> None:
    body = _hook_request_body(tmp_path)

    assert body["cited_files"] == ["docs/review.md"]
    assert body["basis"] == BASIS_SESSION_WINDOW


def _gateway() -> tuple[FastAPI, list[RecordKnowledgeProvenanceRequest]]:
    from api_gateway.routes import knowledge as routes

    app = FastAPI()
    sent: list[RecordKnowledgeProvenanceRequest] = []

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    async def _record(request: RecordKnowledgeProvenanceRequest, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        sent.append(request)
        return DomainJsonResponse(json_payload=json.dumps({"recorded": True, "fqn": FQN}))

    class _GraphStub:
        record_knowledge_provenance = staticmethod(_record)

    class _Pool:
        graph = _GraphStub()

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app, sent


async def _post(app: FastAPI, body: dict[str, Any]) -> Any:  # noqa: ANN401
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        return await client.post(f"/api/v1/projects/{PID}/knowledge/{FQN}/provenance", json=body)


@pytest.mark.asyncio
async def test_the_route_carries_what_the_hook_sent(tmp_path: Path) -> None:
    app, sent = _gateway()

    response = await _post(app, _hook_request_body(tmp_path))

    assert response.status_code == 200, response.text
    assert sent[-1].basis == BASIS_SESSION_WINDOW


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"cited_files": ["a.py"]}, BASIS_SESSION_WINDOW),
        ({"cited_files": ["a.py"], "basis": "cited"}, BASIS_CITED),
    ],
    ids=["a-hook-older-than-the-field", "a-citation"],
)
async def test_the_route_reads_an_unnamed_basis_as_a_window(body: dict[str, Any], expected: str) -> None:
    """A hook installed before the field sends a window without naming it; reading that as a
    citation would bring the false mark back for every machine that has not updated its hooks."""
    app, sent = _gateway()

    response = await _post(app, body)

    assert response.status_code == 200, response.text
    assert sent[-1].basis == expected


@pytest.mark.asyncio
async def test_the_route_refuses_a_basis_it_does_not_know() -> None:
    app, sent = _gateway()

    response = await _post(app, {"cited_files": ["a.py"], "basis": "guess"})

    assert response.status_code == 422
    assert sent == []


class _Graph:
    """The writes `record_knowledge_provenance` asks for; an entry that exists and names no files yet."""

    def __init__(self) -> None:
        self.props: list[dict[str, Any]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher == provenance_links.SET_PROVENANCE_CYPHER:
            self.props.append(params["props"])
            return [{"fqn": FQN}]
        if cypher == provenance_links.READ_PROVENANCE_FILES_CYPHER:
            return [{"fqn": FQN, "entry_fqn": FQN, "provenance_files": None}]
        if "count(r) AS linked" in cypher:
            return [{"linked": 0}]
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("basis", "stored"),
    [("", BASIS_SESSION_WINDOW), (BASIS_SESSION_WINDOW, BASIS_SESSION_WINDOW), (BASIS_CITED, BASIS_CITED)],
    ids=["unnamed", "window", "citation"],
)
async def test_the_servicer_stores_the_basis_it_was_sent(basis: str, stored: str) -> None:
    from graph_service.servicer import GraphServiceImpl

    graph = _Graph()
    service = GraphServiceImpl(repository=graph, audit=AsyncMock())  # type: ignore[arg-type]
    with patch("graph_service.knowledge_write_rpcs.repository_roots.repo_roots", AsyncMock(return_value=())):
        await service.record_knowledge_provenance(RecordKnowledgeProvenanceRequest(
            project_id=PID, fqn=FQN, cited_files=json.dumps(["docs/review.md"]), only_if_absent=True,
            basis=basis,
        ))

    assert graph.props[-1][PROVENANCE_BASIS] == stored
