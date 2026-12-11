"""What a reader holds rides the Read hook's REQUEST LINE, and two servers read that line into a fixed buffer.

KC-0.1 (ADR-157 amendment): the context hook asks `POST .../mcp/hooks/file-context?...&held=<key>.<age>_...`
— at most `HELD_MAX_ITEMS` entries. The hooks reach mcp-server through `http://localhost`, which on an
installation is the ui container's nginx, and nginx refuses a request line longer than one
`large_client_header_buffers` buffer with a bare 414 before mcp-server sees it; behind it, the server
(uvicorn over h11) refuses a request head past h11's limit. Either refusal would reach the hook as a
failed call, and the hook then delivers NOTHING — so the application's cap must sit below both, and the
proxy's value must be SET, not inherited: nginx's default (`4 8k`) was chosen by nobody against this
list (`proxy-limits-must-sit-above-application-caps`).

The line is the one the hook program sends: its context hook reads a ledger longer than the cap, every
entry at the oldest age the list may carry, for a file at a deep path with non-ASCII names on a long
branch, and a stand-in route records the request — so its length is the producer's, not a number
restated here.

**Blind spot, stated where it is read:** this reads the config in the CHECKOUT, not inside a running
`ui` container; an image built before a change to either side is not covered — only a rebuild is.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ai_council_shared.knowledge_redelivery import HELD_MAX_ITEMS, REDELIVERY_WINDOW_MAX_MINUTES
from h11._connection import DEFAULT_MAX_INCOMPLETE_EVENT_SIZE

from tests.hook_invocation_gate import hook_isolation_env, hook_place
from tests.scale_profile import HEADROOM, WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY
from tests.unit.test_hooks.context_program import RenderRoute, install_with_project, render

REPO = Path(__file__).resolve().parents[3]
CONF = REPO / "ui" / "nginx-server-common.conf"
#: h11's own limit for a request head, which uvicorn keeps unless told otherwise. Read from h11, not
#: restated.
SERVER_HEAD_LIMIT = DEFAULT_MAX_INCOMPLETE_EVENT_SIZE
#: Everything in the head besides the request line: Host, Authorization with a bearer token,
#: User-Agent, Accept, Content-Type, Content-Length — measured well under this on the hook's client.
OTHER_HEADERS = 1024

#: Ten times the most entries one reader was shown whole in a day (`tests/scale_profile.py`) —
#: far past the cap, so the ledger the hook reads is the size a heavy reader's could grow to.
LEDGER_LINES = HEADROOM * WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY
#: The other identities at generous widths: a session id, a subagent id, the spawner's session.
SESSION, AGENT, SPAWNER = "0" * 36, "a" * 17, "1" * 36
BRANCH = "feature/" + "x" * 240
DEEP_FILE = Path("services", *(["глубокий-каталог"] * 12), "файл_с_длинным_именем.py")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607


def _widest_request(tmp_path: Path) -> str:
    """The path and query the context hook sends for a reader holding more than it may say, every
    entry at the oldest age the list still carries, for a deep file on a long branch."""
    project = tmp_path / "probe-project"
    (project / DEEP_FILE).parent.mkdir(parents=True)
    (project / DEEP_FILE).write_text("x = 1\n", encoding="utf-8")
    _git(project, "init", "-q", "-b", BRANCH)
    _git(project, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
    oldest = int(time.time()) - (REDELIVERY_WINDOW_MAX_MINUTES - 1) * 60 - 30
    (hook_place("window", SESSION, AGENT) / "knowledge-whole").write_text(
        "".join(f"{oldest} {i:016x}\n" for i in range(max(LEDGER_LINES, HELD_MAX_ITEMS + 1))),
        encoding="utf-8",
    )
    program = install_with_project(tmp_path / "home" / ".claude" / "hooks")
    route = RenderRoute(render(""))
    env = {
        "HOME": str(tmp_path / "home"), "PATH": os.environ["PATH"], "CLAUDE_PROJECT_DIR": str(project),
        "AI_COUNCIL_TOKEN": "tok", "AI_COUNCIL_URL": route.url, "AI_COUNCIL_MCP_URL": f"{route.url}/mcp",
        "AI_COUNCIL_RETRIES": "0", "AI_COUNCIL_SPAWNER_SESSION_ID": SPAWNER, **hook_isolation_env(),
    }
    payload = {"hook_event_name": "PostToolUse", "session_id": SESSION, "agent_id": AGENT, "cwd": str(project),
               "tool_name": "Read", "tool_input": {"file_path": str(project / DEEP_FILE)}}
    try:
        subprocess.run(  # noqa: S603 — the program built from this tree, run as the installer registers it
            [str(program), "--agent", "claude-code", "context"],
            input=json.dumps(payload), capture_output=True, text=True, env=env, check=False, timeout=60,
        )
    finally:
        route.close()
    asked = [path for path in route.asked if "/hooks/file-context" in path]
    assert asked, f"the context hook asked the render route nothing: {route.asked}"
    return asked[-1]


def _held(request: str) -> str:
    return parse_qs(urlsplit(request).query).get("held", [""])[0]


def _buffer() -> int:
    found = re.search(r"^\s*large_client_header_buffers\s+\d+\s+(\d+)([km]?);", CONF.read_text(encoding="utf-8"),
                      re.MULTILINE)
    assert found is not None, (
        f"{CONF.relative_to(REPO)} sets no large_client_header_buffers, so nginx reads the hook's "
        "request line into its default 8 KB — a number nobody chose against HELD_MAX_ITEMS"
    )
    return int(found.group(1)) * {"": 1, "k": 1024, "m": 1024 * 1024}[found.group(2)]


def test_the_widest_held_list_is_the_cap_at_the_oldest_age(tmp_path: Path) -> None:
    """The control: without it a producer that printed nothing would make every length below small."""
    request = _widest_request(tmp_path)
    items = _held(request).split("_")
    assert len(items) == HELD_MAX_ITEMS, len(items)
    assert all(re.fullmatch(r"[0-9a-f]{16}\.\d+", item) for item in items), items[:3]
    assert {item.split(".")[1] for item in items} == {str(REDELIVERY_WINDOW_MAX_MINUTES - 1)}
    query = parse_qs(urlsplit(request).query)
    assert query["branch"] == [BRANCH] and query["path"] == [DEEP_FILE.as_posix()], query.keys()


def test_the_widest_request_line_fits_both_servers(tmp_path: Path) -> None:
    line = f"POST {_widest_request(tmp_path)} HTTP/1.1"
    assert len(line) < _buffer(), (
        f"the widest Read request line is {len(line)} bytes and nginx buffers {_buffer()}: raise "
        "large_client_header_buffers in ui/nginx-server-common.conf or lower HELD_MAX_ITEMS"
    )
    assert len(line) + OTHER_HEADERS < SERVER_HEAD_LIMIT, (
        f"the widest Read request head is ~{len(line) + OTHER_HEADERS} bytes and mcp-server's server "
        f"reads {SERVER_HEAD_LIMIT}: lower HELD_MAX_ITEMS or give uvicorn a larger h11 limit"
    )
