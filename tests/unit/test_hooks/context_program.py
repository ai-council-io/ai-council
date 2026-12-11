"""The context hook as tests drive it since it runs on the program (HK-3.2): `council-hooks --agent
claude-code context`, installed where the installer puts it, its project named by the `config.json`
beside it, against a stand-in render route that answers what the test hands it.

What it does not do: stand in for anything but the render route — a test that needs the gateway,
the project lookup or a second route builds its own.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.council_hooks_program import install_at
from tests.hook_invocation_gate import current_state_root, hook_isolation_env


@dataclass(frozen=True)
class Run:
    """What one call of the hook left: its output, the session's state directory, and what the
    render route was asked with."""

    stdout: str
    session_dir: Path
    asked: tuple[str, ...] = ()
    bodies: tuple[str, ...] = ()

    @property
    def said(self) -> str:
        """The text the model is handed (`additionalContext`), or the output as it is."""
        try:
            answer = json.loads(self.stdout)
        except ValueError:
            return self.stdout
        return str(answer.get("hookSpecificOutput", {}).get("additionalContext", ""))


def render(text: str) -> str:
    """A render route's answer carrying ``text`` and nothing else."""
    return json.dumps({"text": text, "convention_keys": [], "knowledge_shown": [], "receipt": "", "report": None})


def _route(answer: str, asked: list[str], bodies: list[str]) -> type[BaseHTTPRequestHandler]:
    class Route(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            asked.append(self.path)
            bodies.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
            body = answer.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            """Quiet."""

    return Route


class RenderRoute:
    """A stand-in mcp-server whose render route answers ``answer`` and records every path it was
    asked (``asked``) and every body (``bodies``)."""

    def __init__(self, answer: str) -> None:
        self.asked: list[str] = []
        self.bodies: list[str] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _route(answer, self.asked, self.bodies))
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self._server.shutdown()


def install_with_project(hooks_root: Path, project: str = "probe-project", project_id: str = "p-1") -> Path:
    """The program under ``hooks_root``, with a `config.json` beside it naming ``project`` — read
    before any cache or network, so the project does not depend on a warm cache or a live API."""
    shutil.rmtree(hooks_root, ignore_errors=True)
    program = install_at(hooks_root)
    (hooks_root / "ai-council-conventions").mkdir()
    (hooks_root / "ai-council-conventions" / "config.json").write_text(json.dumps({"projects": {project: project_id}}))
    return program


def run_context_hook(
    tmp_path: Path, answer: str, *, session_id: str | None = None, project_id: str = "p-1",
) -> Run:
    """One Read through the hook, in ``session_id`` (else a session of its own), in the project
    ``project_id``, against a route answering ``answer``."""
    program = install_with_project(tmp_path / "hooks", project_id=project_id)
    route = RenderRoute(answer)
    src_file = tmp_path / "some_module.py"
    src_file.write_text("x = 1\n")
    url = route.url
    # Built explicitly: every AI_COUNCIL_* variable of the developer's shell changes the outcome.
    env = {
        "HOME": str(tmp_path), "PATH": os.environ["PATH"], "CLAUDE_PROJECT_DIR": str(tmp_path),
        "AI_COUNCIL_PROJECT_NAME": "probe-project", "AI_COUNCIL_TOKEN": "tok",
        "AI_COUNCIL_URL": url, "AI_COUNCIL_MCP_URL": f"{url}/mcp", "AI_COUNCIL_RETRIES": "0",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        **hook_isolation_env(),
    }
    session_id = session_id or f"test-context-{uuid.uuid4().hex}"
    payload = json.dumps({
        "hook_event_name": "PostToolUse", "session_id": session_id,
        "tool_name": "Read", "tool_input": {"file_path": str(src_file)},
    })
    try:
        proc = subprocess.run(  # noqa: S603 — the program built from this tree
            [str(program), "--agent", "claude-code", "context"],
            input=payload, capture_output=True, text=True, env=env, check=False, timeout=60,
        )
    finally:
        route.close()
    return Run(proc.stdout, current_state_root() / session_id, tuple(route.asked), tuple(route.bodies))


class FileContextServer:
    """mcp-server's render route for a stand that serves ``context`` (a `context-for-path` answer,
    re-read on every request) under the person's ``limits``, answered by mcp-server's own renderer
    (`file_context_route.answer`). Each request's URL is appended to ``asked`` as one line, as the
    stand-in `curl` arm recorded it; anything else is a 404.

    With ``bodies``, each body posted is appended there as one JSON line. ``status``, when given, is
    a file holding the status to answer (read on every request); ``delay_s`` holds every answer that
    long; ``refuse_with``, when set, is the status answered instead of a render; ``instead``, when
    set, is a file whose content is answered instead of the render. Close it with ``close()``;
    ``mcp_url`` is what `AI_COUNCIL_MCP_URL` names.

    With ``rulebook`` (a file of conventions, re-read on every request) it is the project-rules route
    too, answered by mcp-server's own renderer (`rules_route.answer`) under the same ``limits``; its
    requests go to ``asked`` and ``rules_bodies`` the same way, and ``rules_status``, when given, is a
    file holding the status it answers (read on every request; not 200: no render); ``rules_instead``,
    when set, is a file whose content is answered instead of the render. Without a rulebook that route
    is a 404."""

    def __init__(
        self, context: Path, *, asked: Path | None = None, limits: Path | None = None,
        bodies: Path | None = None, status: Path | None = None,
        rulebook: Path | None = None, rules_bodies: Path | None = None, rules_status: Path | None = None,
    ) -> None:
        self.delay_s = 0.0
        self.refuse_with: int | None = None
        self.instead: Path | None = None
        self.bodies, self.status = bodies, status
        self.rulebook, self.rules_bodies, self.rules_status = rulebook, rules_bodies, rules_status
        self.rules_instead: Path | None = None
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _file_context(self, context, asked, limits))
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.mcp_url = f"{self.url}/mcp"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _file_context(
    server: FileContextServer, context: Path, asked: Path | None, limits: Path | None,
) -> type[BaseHTTPRequestHandler]:
    from tests.unit.test_hooks.file_context_route import answer, is_file_context_route  # noqa: PLC0415
    from tests.unit.test_hooks.rules_route import served_limits  # noqa: PLC0415

    class Route(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            if _rules(self, server, asked, limits):
                return
            if not is_file_context_route(self.path):
                self.send_error(404)
                return
            if asked is not None:
                with asked.open("a", encoding="utf-8") as log:
                    log.write(f"{server.url}{self.path}\n")
            time.sleep(server.delay_s)
            if server.refuse_with is not None:
                self.send_error(server.refuse_with)
                return
            served = context.read_text(encoding="utf-8")
            status = int(server.status.read_text(encoding="utf-8")) if server.status else 200
            if server.instead is None and status == 200:
                sent = answer(self, json.loads(served) if served.strip() else {}, served_limits(limits))
            else:
                sent = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                body = server.instead.read_bytes() if server.instead else b"{}"
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            if server.bodies is not None:
                with server.bodies.open("a", encoding="utf-8") as kept:
                    kept.write(json.dumps(sent) + "\n")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            """Quiet."""

    return Route


def _rules(handler: BaseHTTPRequestHandler, server: FileContextServer, asked: Path | None,
           limits: Path | None) -> bool:
    """The project-rules route, when ``handler`` asks it and the server has a rulebook to answer it
    from; False for any other request."""
    from tests.unit.test_hooks.rules_route import answer, is_rules_route, served_limits  # noqa: PLC0415

    if server.rulebook is None or not is_rules_route(handler.path):
        return False
    if asked is not None:
        with asked.open("a", encoding="utf-8") as log:
            log.write(f"{server.url}{handler.path}\n")
    status = int(server.rules_status.read_text(encoding="utf-8")) if server.rules_status else 200
    if status != 200:  # noqa: PLR2004 — HTTP's own number
        handler.send_error(status)
        return True
    if server.rules_instead is not None:
        body = server.rules_instead.read_bytes()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True
    conventions = json.loads(server.rulebook.read_text(encoding="utf-8") or "[]")
    sent = answer(handler, conventions, served_limits(limits))
    if server.rules_bodies is not None:
        with server.rules_bodies.open("a", encoding="utf-8") as kept:
            kept.write(json.dumps(sent) + "\n")
    return True
