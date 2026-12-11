"""Ten times the largest file measured crosses the whole road of `store_knowledge_files` (convention ×10).

The largest file waiting to be moved is a 554 KB task diff (`tests/scale_profile.py`,
`LARGEST_KNOWLEDGE_FILE_BYTES`). Ten times that, in the same shape — diff lines of code, a little
Cyrillic, plus a run of backticks the fence must outgrow — goes through the real bridge as a
subprocess, then through the server's own check and assembler, and must come out whole: the bridge
does not refuse it, the digest survives the wire, and the assembled body is under the server's limit.

The message the bridge sends also crosses mcp-server's HTTP transport, whose MCP SDK refuses a body
over its limit with 413 before parsing it (4 MiB by default, measured live 2026-11-12: a 5.5 MB call
answered 413 and the bridge saw a broken pipe). The message the real bridge produced is put through the
SDK's own limit, configured as `main()` configures it.

What this does not measure: the walls past mcp-server — the gateway, gRPC to graph-service, the Neo4j
property and transaction, the indexer. Those are crossed only by a live write on the stand.

WHAT TURNS IT RED, seen on a copy: the bridge's per-file limit at 1 MiB; the server's body limit at
4 MiB; `main()` started without its own request body limit.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.mcp_config import (
    KNOWLEDGE_FILE_MAX_BYTES,
    KNOWLEDGE_FILES_CALL_MAX_BYTES,
    KNOWLEDGE_FILES_META,
    KNOWLEDGE_FILES_TOOL,
)
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, RequestBodyLimitMiddleware
from mcp_server.knowledge_files import EntryHead, FilePart, render_entry
from mcp_server.server import http_run_options
from mcp_server.tools import knowledge_files_tool as kft
from starlette.types import Message, Receive, Scope, Send

from tests.scale_profile import HEADROOM, LARGEST_KNOWLEDGE_FILE_BYTES
from tests.unit.test_hooks.test_mcp_bridge import (  # noqa: F401
    _run_bridge,
    _write_marker,
    recorder,
)


def _diff_of(size: int) -> bytes:
    """A unified diff of a Java change, `size` bytes or a little more, in the measured shape."""
    hunk = (
        "@@ -184,12 +184,33 @@\n"
        "-        Map<String, Object> token = managedToken(instance, \"durable\");\n"
        "+        Map<String, Object> tokenRequest = GnapJson.obj(\"access\", List.of(\"photos\"));\n"
        "+        // мерило: флаг durable в запросе не определён (§2.1.1)\n"
        "         token(instance.client().rotate(token), \"the rotated durable token\");\n"
    ).encode()
    fence = b"+     * ```java example ```` inside a comment\n"
    return (hunk * (size // len(hunk) + 1)) + fence


def _http_status(limit: int, body: bytes) -> int:
    """What the MCP SDK's own body limit answers a POST of `body`; 200 means it reached the app behind it."""
    answers: list[Message] = []
    pending: list[Message] = [{"type": "http.request", "body": body, "more_body": False}]

    async def app(scope: Scope, receive: Receive, send: Send) -> None:  # noqa: ARG001
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> Message:
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        answers.append(message)

    scope: Scope = {"type": "http", "method": "POST", "path": "/mcp",
                    "headers": [(b"content-length", str(len(body)).encode()), (b"content-type", b"application/json")]}
    asyncio.run(RequestBodyLimitMiddleware(app, limit)(scope, receive, send))
    return next(a["status"] for a in answers if a["type"] == "http.response.start")


def test_ten_times_the_largest_file_crosses_the_bridge_and_is_assembled(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401, F811
    size = HEADROOM * LARGEST_KNOWLEDGE_FILE_BYTES
    tree = tmp_path / "home" / "work"
    tree.mkdir(parents=True)
    subprocess.run(["git", "-C", str(tree), "init", "-q"], check=True, timeout=30)  # noqa: S603, S607
    data = _diff_of(size)
    path = tree / "gnap" / "diff.patch"
    path.parent.mkdir()
    path.write_bytes(data)
    markers = tmp_path / "markers"
    markers.mkdir()
    _write_marker(markers, "session-from-hook")
    call = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": KNOWLEDGE_FILES_TOOL, "arguments": {"project": "p", "files": [{"path": str(path)}]}}})

    _run_bridge(recorder.url, [call], marker_dir=markers, cwd=tree, timeout=60.0,
                extra_env={"HOME": str(tmp_path / "home"), "GIT_CEILING_DIRECTORIES": str(tmp_path)})

    message = recorder.requests[-1]["body"]
    sent = json.loads(message)["params"]["_meta"][KNOWLEDGE_FILES_META]
    assert "refused" not in sent[str(path)], sent[str(path)].get("refused")
    wire = message.encode("utf-8") if isinstance(message, str) else message
    assert _http_status(DEFAULT_MAX_REQUEST_BODY_SIZE, wire) == 413, "control: the SDK's default is the wall"
    assert _http_status(http_run_options()["max_request_body_size"], wire) == 200, (
        "mcp-server refuses the bridge's message for ten times the largest file before reading it"
    )
    arrived = kft._check([FilePart(path=str(path))], sent)
    assert not arrived.problems
    body = render_entry(EntryHead(lead="Raw data.", about="Task 7 diff.", refs="`x`"), [FilePart(path=str(path))],
                        arrived.read)
    assert data.decode() in body, "the file arrives in the body whole"
    assert len(body.encode()) <= kft.ENTRY_BODY_LIMIT_BYTES, "ten times the largest file fits one entry"


@pytest.mark.parametrize("multiple", [HEADROOM])
def test_the_profile_is_what_the_limits_were_set_against(multiple: int) -> None:
    """The limits are numbers with a reason: each holds ten times the profile, by construction."""
    assert multiple * LARGEST_KNOWLEDGE_FILE_BYTES <= KNOWLEDGE_FILE_MAX_BYTES
    assert multiple * LARGEST_KNOWLEDGE_FILE_BYTES <= kft.ENTRY_BODY_LIMIT_BYTES
    assert http_run_options()["max_request_body_size"] >= 2 * KNOWLEDGE_FILES_CALL_MAX_BYTES, (
        "a call at the bridge's budget has no room for JSON escaping in the server's HTTP body"
    )
