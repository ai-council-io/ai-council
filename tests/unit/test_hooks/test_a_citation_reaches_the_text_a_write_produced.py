"""The files a write rests on reach the text that write produced, a revision included (ADR-233; BR-4.3c-2b-3).

An edit or a merge from a branch that is not the entry's own is recorded as a revision of that branch, and graph-service
answers with its address (``revision``: ``<entry>@<n>``). The MCP tool prints it on its receipt; the writer's
``knowledge-provenance`` hook reads the receipt and records the session's files on the text it names — the revision,
not the entry's head, whose citation describes the head's text.

Across the boundary as it runs: the receipt is built by the MCP tool itself (``merge_knowledge`` over a client
answering what graph-service answers), the hook is the installed program, and what it POSTs is read where the
gateway reads it. A receipt of a write the head took names the entry, and the entry is cited (the control).
"""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.waiting import wait_until_blocking

_ENTRY = "p::knowledge/note/target"


class _Council(BaseHTTPRequestHandler):
    """Answers the hook's two questions (its project, the session's files) and keeps what it POSTs."""

    def do_GET(self) -> None:  # noqa: N802 — the stdlib names it
        if self.path.startswith("/mcp/hooks/project"):
            self._answer({"project_id": "p", "matched_by": "name"})
        elif "/cited-files" in self.path:
            self._answer({"cited_files": ["svc/a.py"]})
        else:
            self._answer({})

    def do_POST(self) -> None:  # noqa: N802 — the stdlib names it
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.path, body))  # type: ignore[attr-defined]
        self._answer({"recorded": True})

    def _answer(self, doc: dict[str, Any]) -> None:
        body = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        return


@pytest.fixture
def council() -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Council)
    httpd.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


async def _merge_receipt(answer: dict[str, Any]) -> str:
    """The receipt the MCP tool prints for a merge graph-service answered with ``answer``."""
    from mcp_server.tools import knowledge_tool as kt  # noqa: PLC0415 — the renderer whose receipt the hook reads

    class _Client:
        async def merge_knowledge(self, _pid: str, _data: dict[str, Any], *, line: object) -> dict[str, Any]:
            return answer

    with (
        patch.object(kt, "resolve_project", AsyncMock(return_value="p")),
        patch.object(kt, "get_client", return_value=_Client()),
        patch.object(kt, "measured_writer_line", AsyncMock(return_value=None)),
    ):
        tool = getattr(kt.merge_knowledge, "fn", kt.merge_knowledge)
        return str(await tool(
            target_fqn=_ENTRY, source_fqns=["p::knowledge/note/old"], project="p", merged_content="merged",
        ))


def _cited_text(tmp_path: Path, council: ThreadingHTTPServer, receipt: str) -> str:
    """Run the hook on the merge's receipt; the text whose provenance it POSTs."""
    (tmp_path / "home").mkdir(exist_ok=True)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    url = f"http://127.0.0.1:{council.server_address[1]}"
    payload = {
        "session_id": "s-1", "hook_event_name": "PostToolUse", "cwd": str(work),
        "tool_name": "mcp__ai-council__merge_knowledge", "tool_input": {"target_fqn": _ENTRY},
        "tool_response": json.dumps({"result": receipt}),
    }
    done = subprocess.run(  # noqa: S603 — the program under test
        [str(program()), "--agent", "claude-code", "knowledge-provenance"],
        input=json.dumps(payload), capture_output=True, text=True, check=False, timeout=60,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(tmp_path / "home"), **hook_isolation_env(),
            "CLAUDE_PROJECT_DIR": str(work), "AI_COUNCIL_URL": url, "AI_COUNCIL_MCP_URL": f"{url}/mcp",
            "AI_COUNCIL_API_TOKEN": "tok", "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "AI_COUNCIL_HOOKS_ROOT": str(tmp_path / "hooks-root"),
        },
    )
    assert done.returncode == 0, done.stderr
    wait_until_blocking(lambda: bool(council.seen), "the citation to reach Council")  # type: ignore[attr-defined]
    path, body = council.seen[0]  # type: ignore[attr-defined]
    assert json.loads(body)["cited_files"] == ["svc/a.py"]
    prefix, suffix = "/api/v1/projects/p/knowledge/", "/provenance"
    assert path.startswith(prefix) and path.endswith(suffix), path
    return unquote(path[len(prefix):-len(suffix)])


@pytest.mark.asyncio
async def test_a_merge_recorded_as_a_revision_of_the_writer_s_branch_cites_the_revision(
    tmp_path: Path, council: ThreadingHTTPServer,
) -> None:
    receipt = await _merge_receipt({
        "fqn": _ENTRY, "revision": f"{_ENTRY}@2", "title": "Target", "linked_count": 0, "deleted_count": 1,
    })

    assert _cited_text(tmp_path, council, receipt) == f"{_ENTRY}@2"


@pytest.mark.asyncio
async def test_a_merge_the_head_took_cites_the_entry(tmp_path: Path, council: ThreadingHTTPServer) -> None:
    receipt = await _merge_receipt({"fqn": _ENTRY, "title": "Target", "linked_count": 0, "deleted_count": 1})

    assert _cited_text(tmp_path, council, receipt) == _ENTRY
