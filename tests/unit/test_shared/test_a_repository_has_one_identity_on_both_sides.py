"""The hook program and mcp-server compare one value, computed by two copies of one formula.

The hook program ships to machines with no `ai_council_shared`, so it carries its own copy
(`council-hooks/src/git.rs`: `identity`, `remote_digest`), and nothing between the two would fail on a
difference: the server would simply stop recognising the project's repositories and answer "not this
project's" for every file of a sibling clone. So both copies are run on one table — the program's as it
crosses the wire: the `remote` its project lookup sends for a checkout whose `origin` is the address.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from ai_council_shared.repo_identity import identity_digest, repository_identity

from tests.council_hooks_program import install_at
from tests.hook_invocation_gate import hook_isolation_env


class _Lookup(BaseHTTPRequestHandler):
    """mcp-server's project route as a recorder: every lookup's query, answered with no project."""

    asked: list[str] = []

    def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
        type(self).asked.append(self.path)
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
        """Quiet."""


def _sent_remote(tmp_path: Path, address: str) -> str:
    """The `remote` the program's project lookup sends for a checkout whose origin is ``address``."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)  # noqa: S603, S607
    subprocess.run(["git", "-C", str(checkout), "config", "remote.origin.url", address], check=True)  # noqa: S603, S607
    program = install_at(tmp_path / "home" / ".claude" / "hooks")
    handler = type("Lookup", (_Lookup,), {"asked": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    env = {
        **hook_isolation_env(), "PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"),
        "CLAUDE_PROJECT_DIR": str(checkout), "AI_COUNCIL_TOKEN": "tok", "AI_COUNCIL_URL": url,
        "AI_COUNCIL_MCP_URL": f"{url}/mcp", "AI_COUNCIL_RETRIES": "0",
    }
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": f"s-{uuid.uuid4()}",
               "cwd": str(checkout), "prompt": "which project is this?"}
    try:
        subprocess.run(  # noqa: S603 — the program built from this tree, run as the installer registers it
            [str(program), "--agent", "claude-code", "project-conventions"],
            input=json.dumps(payload), capture_output=True, text=True, env=env, check=False, timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()
    lookups = [path for path in handler.asked if urlsplit(path).path == "/mcp/hooks/project"]
    assert lookups, f"the program asked no project lookup: {handler.asked}"
    return parse_qs(urlsplit(lookups[-1]).query, keep_blank_values=True).get("remote", [""])[0]


@pytest.mark.parametrize("address", [
    "https://gl.example.test/group/repo.git",
    "https://gl.example.test:443/group/repo.git",
    "https://gl.example.test/group/repo/",
    "https://oauth2:token@gl.example.test/group/repo.git",
    "ssh://git@gl.example.test:2222/group/repo.git",
    "git@gl.example.test:group/repo.git",
    "gl.example.test:group/repo",
    "  https://GL.Example.Test/Group/Repo.git  ",
    "/srv/git/repo.git",
    "file:///srv/git/repo",
    "",
    "   ",
    "https://",
    "not a repository",
])
def test_both_copies_answer_alike(address: str, tmp_path: Path) -> None:
    assert _sent_remote(tmp_path, address) == identity_digest(repository_identity(address))


def test_the_table_is_not_empty_handed(tmp_path: Path) -> None:
    """CONTROL: the comparison above is between real answers."""
    assert repository_identity("git@gl.example.test:group/repo.git") == "gl.example.test/group/repo"
    assert len(identity_digest("gl.example.test/group/repo")) == 16
    assert _sent_remote(tmp_path, "git@gl.example.test:group/repo.git") == identity_digest("gl.example.test/group/repo")
