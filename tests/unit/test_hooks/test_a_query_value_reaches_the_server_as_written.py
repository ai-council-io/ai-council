"""A value the hooks put into a query string reaches the server as it was written.

A file path is whatever the person named their file, and pasted into a URL three kinds of names
never arrived as themselves:

    Cyrillic   raw bytes in the request line; the gateway answered 400 before authentication
               (measured on the local stand 2026-09-28: Cyrillic 400, the ASCII control 401)
    a space    curl refused the URL outright (rc=3), and the hook reported the SERVICE as
               unavailable — a false outage banner for a file name
    & or #     the value was cut: `&` began a new parameter, `#` began a fragment never sent

In each case the context for that file — its conventions and knowledge — was simply not delivered,
and the branch observation riding on the same request was lost. The hook program encodes every
value (`project::query_string`), and a gate over every shipped shell script keeps the pasted shape
from coming back there.

The end-to-end cases run the real hook program against a real HTTP server on a loopback port: the
encoding under test is what goes on the wire, and only a server can say what arrived.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import install_with_project
from tests.unit.test_hooks.file_context_route import answer
from tests.unit.test_hooks.test_hooks_run_on_bash_3_2 import INSTALLER, _shipped

REPO = Path(__file__).resolve().parents[3]

# ---------------------------------------------------------------------------------------------
# End to end: the real hook, the real curl, a real server
# ---------------------------------------------------------------------------------------------


class _Recorder(BaseHTTPRequestHandler):
    """Answers every GET with an empty but valid body, the file-context route with mcp-server's own
    render of an empty context, and remembers the request target."""

    def do_POST(self) -> None:  # noqa: N802 — the stdlib names it
        self.server.seen.append(self.path)  # type: ignore[attr-defined]
        answer(self, {"conventions": [], "knowledge": []})

    def do_GET(self) -> None:  # noqa: N802 — the stdlib names it
        self.server.seen.append(self.path)  # type: ignore[attr-defined]
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        return


@pytest.fixture
def server() -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    httpd.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


def _on_branch(project: Path, branch: str) -> None:
    """Make the project a repository whose HEAD is `branch`, with one commit so HEAD resolves."""
    def git(*args: str) -> None:
        subprocess.run(  # noqa: S603
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
            cwd=str(project), capture_output=True, text=True, check=True,
        )
    git("init", "-q")
    git("checkout", "-q", "-b", branch)
    git("add", "-A")
    git("commit", "-q", "-m", "fixture")


def _read_through_the_hook(
    tmp_path: Path, url: str, rel_path: str, *, branch: str | None = None,
) -> None:
    project = tmp_path / "proj"
    target = project / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x = 1\n", encoding="utf-8")
    if branch is not None:
        _on_branch(project, branch)
    # The context hook runs on the program since HK-3.2; its project is named beside it.
    program = install_with_project(tmp_path / "hooks", project.name, str(uuid.uuid4()))
    (tmp_path / "home").mkdir(exist_ok=True)
    body = {
        "hook_event_name": "PostToolUse", "session_id": "sess-" + uuid.uuid4().hex[:8],
        "cwd": str(project), "tool_name": "Read", "tool_input": {"file_path": str(target)},
    }
    subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program), "--agent", "claude-code", "context"],
        input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
        cwd=str(project),
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            **hook_isolation_env(),
            "CLAUDE_PROJECT_DIR": str(project),
            "AI_COUNCIL_URL": url,
            "AI_COUNCIL_MCP_URL": f"{url}/mcp",
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        },
    )


@pytest.mark.parametrize("rel_path", [
    "docs/plain.md",            # the control: an instrument that cannot see a path is not proof
    "docs/тест.md",
    "docs/release notes.md",
    "docs/a&b.md",
    "docs/issue #42.md",
    "docs/a+b=c%d;e,f.md",       # every byte a query parser reads as syntax
])
def test_a_path_reaches_the_server_as_it_was_written(
    tmp_path: Path, server: ThreadingHTTPServer, rel_path: str,
) -> None:
    url = f"http://127.0.0.1:{server.server_address[1]}"
    _read_through_the_hook(tmp_path, url, rel_path)

    asked = [p for p in server.seen if "/hooks/file-context" in p]  # type: ignore[attr-defined]
    assert asked, (
        f"no context request reached the server for {rel_path!r} — curl refused the URL the "
        f"hook built, and the file got no context at all. Seen: {server.seen}"  # type: ignore[attr-defined]
    )
    got = parse_qs(urlsplit(asked[0]).query, keep_blank_values=True).get("path")
    assert got == [rel_path], f"the server was asked about {got!r}, not {rel_path!r}"


@pytest.mark.parametrize("branch", [
    "feature/plain",            # the control
    "feature/тест",
    "fix/a&b",
    "feature/c++",              # `+` is a space to a query parser: pasted, it arrives changed
    "issue#42",
])
def test_a_branch_reaches_the_server_as_it_was_written(
    tmp_path: Path, server: ThreadingHTTPServer, branch: str,
) -> None:
    """The branch decides which knowledge the reader is shown (ADR-061). A name the pasted query
    could not carry was DROPPED by a guard, so a reader on `fix/a&b` was served as a reader on no
    branch at all; a `+` would have been read back as a space."""
    url = f"http://127.0.0.1:{server.server_address[1]}"
    _read_through_the_hook(tmp_path, url, "docs/plain.md", branch=branch)

    asked = [p for p in server.seen if "/hooks/file-context" in p]  # type: ignore[attr-defined]
    assert asked, f"no context request reached the server. Seen: {server.seen}"  # type: ignore[attr-defined]
    got = parse_qs(urlsplit(asked[0]).query, keep_blank_values=True).get("branch")
    assert got == [branch], f"the server was told the branch is {got!r}, not {branch!r}"


# ---------------------------------------------------------------------------------------------
# The class, gated: no shipped script pastes a value into a query string
# ---------------------------------------------------------------------------------------------

#: `?name=$…` or `&name=$…` — a parameter whose value is a shell expansion pasted in as is.
PASTED = re.compile(r"[?&][A-Za-z_][A-Za-z0-9_]*=\$")


def _pasted(text: str) -> list[str]:
    return [
        line.strip() for line in text.splitlines()
        if PASTED.search(line) and not line.lstrip().startswith("#")
    ]


def test_the_detector_sees_the_shape_it_forbids() -> None:
    """Without a known violation the gate below would pass on a detector that sees nothing."""
    assert _pasted('curl "${AI_COUNCIL_URL}/x?path=${REL_PATH}&branch=$BRANCH"')
    assert _pasted('WINDOW="&redelivery_window_minutes=${W}"')
    assert not _pasted('curl "${AI_COUNCIL_URL}/x?$(encode path "$REL_PATH")"')
    assert not _pasted("# a comment quoting ?path=${REL_PATH} is not code")


def test_no_shipped_script_pastes_a_value_into_a_query_string() -> None:
    scripts = _shipped()
    # A known answer, not a count: the installer ships in the archive and is shell.
    assert INSTALLER in scripts, f"the population stopped seeing the installer: {scripts}"
    offenders = [
        f"{path.relative_to(REPO)}: {line}"
        for path in scripts
        for line in _pasted(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "a value pasted into a query string reaches the server as whatever bytes it happens to "
        "be — encode each value (python3's urllib.parse.urlencode) instead:\n  "
        + "\n  ".join(offenders)
    )
