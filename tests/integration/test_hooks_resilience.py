"""Integration: the hook program resolves the directory it stands in through mcp-server's project
route, which matches it against the gateway's tenant-scoped listing — including a project owned by a
company the caller's token was not minted in (ADR-041).

Every other hook test seeds the resolver's cache (`council-hooks place project-resolution`) so no
network is needed, which is precisely how a resolution regression shipped unnoticed: the listing
became company-scoped, the hooks kept asking for the unscoped view, and every hook that needs a
project id fell silent instead of failing. Since HK-1.2 (step 5) the hook asks mcp-server
(`GET /mcp/hooks/project`) and mcp-server reads the listing. These tests drive the whole road over
real HTTP: a real hook of the program (`project-conventions`, which resolves the project on every
prompt and logs what it found), the real route served by uvicorn, the real gateway client, and a
gateway stub that enforces the same scoping rule the real one does.

The program's retries and its "AI Council UNAVAILABLE" notice are held in its own crate:
`council-hooks/tests/retry_parity.rs` and `council-hooks/tests/context_hook.rs`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.free_port import free_port
from tests.hook_invocation_gate import hook_isolation_env, hook_place

_SCOPED_PROJECT_ID = "aaaaaaaa-1111-2222-3333-444444444444"
_OTHER_TENANT_PROJECT_ID = "bbbbbbbb-5555-6666-7777-888888888888"


class _TenantScopedProjectsHandler(BaseHTTPRequestHandler):
    """``GET /api/v1/projects`` that hides other tenants unless asked.

    Mirrors the gateway: the default listing carries only the caller's active
    company; ``all_companies=true`` widens it to everything the caller can
    reach — every tenant for a platform admin, every company they belong to
    for anyone else.
    """

    def do_GET(self) -> None:  # noqa: N802
        path, _, query = self.path.partition("?")
        if path != "/api/v1/projects":
            self.send_response(404)
            self.end_headers()
            return
        in_company = {
            "id": _SCOPED_PROJECT_ID,
            "name": "same-tenant-project",
            "repository_url": "/clones/same-tenant-project",
            "repositories": [],
        }
        other_tenant = {
            "id": _OTHER_TENANT_PROJECT_ID,
            "name": "other-tenant-project",
            "repository_url": "/clones/other-tenant-project",
            "repositories": [{"name": "other-tenant-repo", "local_path": None}],
        }
        projects = [in_company]
        if "all_companies=true" in query:
            projects.append(other_tenant)
        payload = json.dumps({"projects": projects, "total": len(projects)})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload.encode())

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
        return


@pytest.fixture()
def projects_road(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The MCP endpoint a hook dials: the real project route, reading a tenant-scoped gateway stub."""
    import mcp_server.client as client_module  # noqa: PLC0415
    import uvicorn  # noqa: PLC0415
    from mcp_server.gateway_client import AsyncHTTPClient  # noqa: PLC0415
    from mcp_server.hook_delivery.route import answer_project_lookup  # noqa: PLC0415
    from starlette.applications import Starlette  # noqa: PLC0415
    from starlette.routing import Route  # noqa: PLC0415

    gateway_port = free_port()
    gateway = HTTPServer(("127.0.0.1", gateway_port), _TenantScopedProjectsHandler)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    monkeypatch.setattr(client_module, "_client", AsyncHTTPClient(base_url=f"http://127.0.0.1:{gateway_port}"))

    mcp_port = free_port()
    app = Starlette(routes=[Route("/mcp/hooks/project", answer_project_lookup, methods=["GET"])])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=mcp_port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started and thread.is_alive():
        threading.Event().wait(0.02)
    try:
        yield f"http://127.0.0.1:{mcp_port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        gateway.shutdown()


def _resolve(mcp_url: str, project_name: str, tmp_path: Path) -> tuple[str, str]:
    """(the project id the hook went on with, what it logged mcp-server's answer resolved to: the id
    and the repository prefix) for a directory named ``project_name`` — never resolved before: the cache
    lives under this test's private state root (ADR-123). Read from the hook's log, not from its cache:
    the stand-in serves no rules route, and the hook drops the cache on that 404."""
    directory = f"/somewhere/{project_name}"
    hook_place("project-resolution", directory, project_name).unlink(missing_ok=True)
    env = {
        **hook_isolation_env(),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path / "home"),
        "AI_COUNCIL_HOOKS_ROOT": str(tmp_path / "hooks-root"),
        "CLAUDE_PROJECT_DIR": directory,
        "AI_COUNCIL_MCP_URL": mcp_url,
        "AI_COUNCIL_API_TOKEN": "aic_test-token",
        "AI_COUNCIL_TIMEOUT": "5",
    }
    payload = {"session_id": f"s-{uuid.uuid4()}", "hook_event_name": "UserPromptSubmit",
               "cwd": directory, "prompt": "what is this project?"}
    subprocess.run(  # noqa: S603 — the hook program built from this tree, run as the installer registers it
        [str(program()), "--agent", "claude-code", "project-conventions"],
        input=json.dumps(payload), text=True, capture_output=True, timeout=60, check=False, env=env,
    )
    log = Path(env["AI_COUNCIL_HOOK_LOG_FILE"]).read_text(encoding="utf-8")
    found = re.findall(r"\[project-conventions:\d+\] STEP: project=(\S+)", log)
    resolved = re.findall(r"\[project-conventions:\d+\] STEP: project resolved by \S+: (.+)", log)
    return (found[-1] if found else ""), (resolved[-1] if resolved else "")


def test_resolve_project_finds_project_outside_the_token_company(projects_road: str, tmp_path: Path) -> None:
    """A project in another tenant still resolves — the regression that killed the gate.

    The token is bound to one company at mint time; the directory the hook stands
    in belongs to whichever tenant owns that project. Without ``all_companies``
    the listing hides it and the hook resolves nothing.
    """
    found, resolved = _resolve(projects_road, "other-tenant-project", tmp_path)

    assert found == _OTHER_TENANT_PROJECT_ID, resolved


def test_resolve_project_still_matches_within_the_token_company(projects_road: str, tmp_path: Path) -> None:
    """The ordinary same-tenant case is unaffected by the widened query."""
    found, _ = _resolve(projects_road, "same-tenant-project", tmp_path)

    assert found == _SCOPED_PROJECT_ID


def test_resolve_project_keeps_repo_prefix_for_multi_repo_projects(projects_road: str, tmp_path: Path) -> None:
    """ADR-046 repo-name match survives: id plus the repo prefix for path matching."""
    found, resolved = _resolve(projects_road, "other-tenant-repo", tmp_path)

    assert found == _OTHER_TENANT_PROJECT_ID
    assert resolved.split() == [_OTHER_TENANT_PROJECT_ID, "other-tenant-repo"], resolved


def test_resolve_project_reports_failure_for_an_unknown_directory(projects_road: str, tmp_path: Path) -> None:
    """A directory that is not a Council project resolves to nothing, quietly."""
    found, resolved = _resolve(projects_road, "not-a-council-project", tmp_path)

    assert (found, resolved) == ("", ""), "an answer with no id is not taken"
