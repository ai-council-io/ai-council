"""E2E tests for the deterministic context-delivery hooks (A1).

Subprocess-runs the real hook program (council-hooks, HK-3.2/3.3) against a scripted local HTTP server
(the only mocked boundary), exercising the full chain:
hook stdin payload → guards → project resolution → HTTP → formatted output.

Covers:
- ``council-hooks completion-check`` (Stop): blocks the stop once per session with the
  rendered checklist; respects stop_hook_active; fails open when the
  endpoint is down.
- ``council-hooks context`` (PreToolUse Write|Edit): delivers the full text of a bound
  convention before an edit — the A1 acceptance that convention delivery
  does not depend on the agent calling any MCP tool.
"""
from __future__ import annotations

import json
import subprocess
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.free_port import free_port
from tests.hook_invocation_gate import hook_isolation_env, hook_path
from tests.scale_profile import FILES_IN_ONE_CHECKPOINT, HEADROOM
from tests.unit.test_hooks.file_context_route import answer, is_file_context_route


def _completion_hook() -> list[str]:
    """The end-of-turn checkpoint as Claude Code's registration runs it: the program (HK-3.3)."""
    return [str(program()), "--agent", "claude-code", "completion-check"]

_CHECKLIST_TEXT = "## Completion Check\n- [ ] All tests pass\n- [ ] Must-convention: no-god-service"
_CONVENTION_BODY = "API Gateway must be a thin proxy. Business logic belongs in domain services."


#: What the gateway's `context-for-path` answers for the edited file.
_CONTEXT = {
    "summary": "Gateway routes module",
    "conventions": [{
        "name": "No smart API gateway",
        "severity": "must",
        "description": _CONVENTION_BODY,
        "fqn": "proj::convention/no-smart-api-gateway",
    }],
    "smells": [],
    "findings": [],
    "knowledge": [],
}


class _ScriptedHandler(BaseHTTPRequestHandler):
    """Serves mcp-server's completion-check and file-context routes (the file context rendered by
    mcp-server's own renderer, as the route does since HK-1.2)."""

    def do_POST(self) -> None:  # noqa: N802
        if is_file_context_route(self.path):
            answer(self, _CONTEXT)
            return
        if "/mcp/hooks/completion-check" in self.path:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = _CHECKLIST_TEXT.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
        return


@pytest.fixture()
def scripted_server() -> Iterator[str]:
    port = free_port()
    server = HTTPServer(("127.0.0.1", port), _ScriptedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()


@pytest.fixture()
def git_repo(tmp_path: Path) -> Path:
    """Git repo with a committed baseline and an uncommitted .py change."""
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    f = repo / "svc.py"
    f.write_text("x = 1\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    f.write_text("x = 2\n")
    return repo


def _repo_with_only(tmp_path: Path, relpath: str) -> Path:
    """A repo whose ONLY uncommitted change is `relpath` — the discriminating input.

    The old include-list (`py|proto|tsx|ts`) answers "no significant changes" for a `.php`
    file, and so does the fixed version for a vendored one under `node_modules/`; a test
    that only ever changes `svc.py` cannot tell the two apart.
    """
    repo = tmp_path / "proj-only"
    (repo / Path(relpath).parent).mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    f = repo / relpath
    f.write_text("v1\n")
    subprocess.run(["git", "add", "-f", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    f.write_text("v2\n")
    return repo


def _context_hook() -> list[str]:
    """The context hook as the installer registers it: the program's subcommand (HK-3.2)."""
    return [str(program()), "--agent", "claude-code", "context"]


def _run_hook(
    hook: Path | list[str],
    payload: dict[str, object],
    repo: Path,
    base_url: str,
    project_name: str,
) -> subprocess.CompletedProcess[str]:
    # Pre-seed the project-id cache so hook_resolve_project short-circuits.
    # Unique id per project name keeps the per-directory dedup keys distinct.
    hook_path("hook_project_resolution_file", str(repo), project_name).write_text(f"pid-{project_name}")
    # The session's directory, as every agent's payload names it; the program reads the tree from it.
    payload = {"cwd": str(repo), **payload}
    env = {
        "AI_COUNCIL_API_TOKEN": "test-token",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(repo),
        "CLAUDE_PROJECT_DIR": str(repo),
        "AI_COUNCIL_PROJECT_NAME": project_name,
        "AI_COUNCIL_URL": base_url,
        "AI_COUNCIL_MCP_URL": f"{base_url}/mcp",
        "AI_COUNCIL_TIMEOUT": "2",
        "AI_COUNCIL_CONNECT_TIMEOUT": "1",
        "AI_COUNCIL_RETRIES": "1",
        "AI_COUNCIL_RETRY_DELAY": "0",
        "AI_COUNCIL_HOOK_LOG": "0",
        # This test's private places, never the ones live sessions share (ADR-123).
        **hook_isolation_env(),
    }
    return subprocess.run(  # noqa: S603
        hook if isinstance(hook, list) else ["/bin/bash", str(hook)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )


def _report_edit(repo: Path, url: str, project: str, session: str, path: str) -> None:
    event = {
        "hook_event_name": "PostToolUse", "session_id": session,
        "tool_name": "Edit", "tool_input": {"file_path": str(repo / path)},
    }
    result = _run_hook(
        [str(program()), "--agent", "claude-code", "agent-telemetry"],
        event, repo, url, project,
    )
    assert result.returncode == 0, result.stderr


class TestCompletionCheckHook:
    def test_foreign_changes_do_not_hold_a_read_only_session(
        self, scripted_server: str, git_repo: Path,
    ) -> None:
        for i in range(FILES_IN_ONE_CHECKPOINT * HEADROOM):
            (git_repo / f"foreign-{i}.py").write_text("x = 2\n")
        name = f"a1t-{uuid.uuid4().hex[:8]}"
        _report_edit(git_repo, scripted_server, name, "writer", "svc.py")
        result = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": "reader"}, git_repo,
            scripted_server, name,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""

    def test_blocks_stop_once_with_checklist(
        self, scripted_server: str, git_repo: Path,
    ) -> None:
        session = f"s-{uuid.uuid4()}"
        name = f"a1t-{uuid.uuid4().hex[:8]}"
        _report_edit(git_repo, scripted_server, name, session, "svc.py")
        result = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": session}, git_repo,
            scripted_server, name,
        )
        assert result.returncode == 0, result.stderr
        out = json.loads(result.stdout)
        assert out["decision"] == "block"
        assert "Completion Check" in out["reason"]
        assert "no-god-service" in out["reason"]

        # Second stop in the same session: silent (once per session).
        again = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": session}, git_repo,
            scripted_server, name,
        )
        assert again.returncode == 0
        assert again.stdout.strip() == ""

    def test_skips_when_stop_hook_active(
        self, scripted_server: str, git_repo: Path,
    ) -> None:
        name = f"a1t-{uuid.uuid4().hex[:8]}"
        result = _run_hook(
            _completion_hook(),
            {"hook_event_name": "Stop", "session_id": f"s-{uuid.uuid4()}", "stop_hook_active": True},
            git_repo, scripted_server, name,
        )
        assert result.returncode == 0
        assert result.stdout.strip() == ""

    def test_fails_open_when_endpoint_down(self, git_repo: Path) -> None:
        """Nothing is blocked, and the person is told — with the cause it actually had.

        Silence was the defect ADR-206 removed (2026-10-16): since then a miss is said to the
        person. A server that is not there refused the connection at once, so the sentence must
        not say it "did not answer within" a wait nobody spent.
        """
        name = f"a1t-{uuid.uuid4().hex[:8]}"
        port = free_port()  # nothing listening
        url = f"http://127.0.0.1:{port}"
        session = f"s-{uuid.uuid4()}"
        _report_edit(git_repo, url, name, session, "svc.py")
        result = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": session}, git_repo,
            url, name,
        )
        assert result.returncode == 0
        out = json.loads(result.stdout)
        assert out.get("decision") != "block", out
        said = str(out.get("systemMessage", ""))
        assert "not delivered" in said and "could not be reached" in said, said
        assert "did not answer within" not in said, said

    def test_fires_on_a_php_only_change(
        self, tmp_path: Path, scripted_server: str,
    ) -> None:
        """A PHP project must get the checkpoint too — significance is not a language list."""
        repo = _repo_with_only(tmp_path, "index.php")
        session, name = f"php-{uuid.uuid4().hex[:8]}", f"phpproj-{uuid.uuid4().hex[:8]}"
        _report_edit(repo, scripted_server, name, session, "index.php")
        result = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": session}, repo,
            scripted_server, name,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip(), "a .php-only change left the checkpoint silent"
        assert json.loads(result.stdout)["decision"] == "block"

    def test_silent_when_the_only_change_is_excluded(
        self, tmp_path: Path, scripted_server: str,
    ) -> None:
        """The exclude pattern from config.json still holds: vendored files are not work."""
        repo = _repo_with_only(tmp_path, "node_modules/x.js")
        session, name = f"vend-{uuid.uuid4().hex[:8]}", f"vendproj-{uuid.uuid4().hex[:8]}"
        _report_edit(repo, scripted_server, name, session, "node_modules/x.js")
        result = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": session}, repo,
            scripted_server, name,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == ""

    def test_silent_without_significant_changes(
        self, scripted_server: str, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "clean"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
        (repo / "a.py").write_text("x = 1\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
        name = f"a1t-{uuid.uuid4().hex[:8]}"
        result = _run_hook(
            _completion_hook(), {"hook_event_name": "Stop", "session_id": f"s-{uuid.uuid4()}"}, repo,
            scripted_server, name,
        )
        assert result.returncode == 0
        assert result.stdout.strip() == ""


class TestPreEditConventionDelivery:
    """A1 acceptance: editing a file with a bound convention delivers its
    FULL text through the PreToolUse hook — zero agent-initiated MCP calls."""

    def test_pre_edit_delivers_full_convention_text(
        self, scripted_server: str, git_repo: Path,
    ) -> None:
        name = f"a1t-{uuid.uuid4().hex[:8]}"
        # A session of its own, like every sibling here. Without one the payload lands in the
        # hook's shared `nosession` bucket, whose `conventions-delivered` registry holds a rule
        # back for 20 minutes — so a second run inside that window saw the rule "already
        # delivered" and failed (measured 2026-09-22: written 00:30:55, withheld at 00:49:27).
        payload = {
            "session_id": f"s-{uuid.uuid4()}",
            "tool_name": "Edit",
            "tool_input": {"file_path": str(git_repo / "svc.py")},
        }
        result = _run_hook(
            _context_hook(), payload, git_repo, scripted_server, name,
        )
        assert result.returncode == 0, result.stderr
        assert _CONVENTION_BODY in result.stdout
        assert "[MUST]" in result.stdout
