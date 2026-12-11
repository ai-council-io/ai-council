"""The KB gate's refusal describes THIS installation, not the machine it was written on.

When the knowledge tools fail, the refusal is all an agent has to go on, and it used to carry
the author's stand: `http://localhost:8090/mcp`, `docker logs ai-council-mcp-server-1`, "the
context hook reaches the gateway over port 80". On a customer's machine the client talks to a
remote Council through the stdio bridge, and an agent there followed the text: it told its user
that Council ran locally and that no data left the machine, and prepared `docker logs` and an
`initialize` POST against a port nothing listened on (agent report 2026-09-26).

The gate already reads the client's registration to decide whether the tools exist at all. The
same read names the address the client actually uses, and the refusal says that one — never a
token, which sits in the same registration.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from pathlib import Path

from tests.council_hooks_program import kb_gate
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.gate_stand import gate_refused

HOOKS = Path(__file__).resolve().parents[3] / "scripts" / "hooks" / "ai-council-conventions"
PROJECT = "a1000000-0000-4000-8000-00000000ab01"
SECRET = "aic_secret-token-that-must-never-be-printed"


def _bridge(url: str) -> dict[str, object]:
    """The registration install-hooks.sh writes: the stdio bridge, the address in its env."""
    return {
        "type": "stdio", "command": "/home/someone/.claude/hooks/ai-council-bin/council-hooks",
        "args": ["mcp-bridge"],
        "env": {"AI_COUNCIL_MCP_URL": url, "AI_COUNCIL_MCP_TOKEN": SECRET},
    }


def _direct(url: str) -> dict[str, object]:
    return {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {SECRET}"}}


def _refusal(
    tmp_path: Path, *, user: dict | None = None, project: dict | None = None,
    local: dict | None = None, above: dict | None = None,
    api_url: str = "https://council.example.test",
) -> str:
    hooks = tmp_path / "hooks"
    shutil.copytree(HOOKS, hooks)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "x.py").write_text("x = 1\n", encoding="utf-8")
    config = json.loads((hooks / "config.json").read_text(encoding="utf-8"))
    config.update({"api_url": api_url, "projects": {proj.name: PROJECT}})
    (hooks / "config.json").write_text(json.dumps(config), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    claude_json: dict[str, object] = {}
    if user is not None:
        claude_json["mcpServers"] = {"ai-council": user}
    if local is not None:
        # Local scope, the default of `claude mcp add`: the same file, under the project's path.
        claude_json["projects"] = {str(proj): {"mcpServers": {"ai-council": local}}}
    if claude_json:
        (home / ".claude.json").write_text(json.dumps(claude_json))
    if project is not None:
        (proj / ".mcp.json").write_text(json.dumps({"mcpServers": {"ai-council": project}}))
    if above is not None:
        (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"ai-council": above}}))
    body = {
        "hook_event_name": "PreToolUse", "session_id": "sess-" + uuid.uuid4().hex[:8],
        "cwd": str(proj), "tool_name": "Read", "tool_input": {"file_path": str(proj / "x.py")},
    }
    proc = subprocess.run(  # noqa: S603
        kb_gate(hooks),
        input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
        cwd=str(proj),
        env={
            "PATH": "/usr/bin:/bin", "HOME": str(home), "CLAUDE_PROJECT_DIR": str(proj),
            "AI_COUNCIL_URL": api_url, **hook_isolation_env(),
        },
    )
    assert proc.stdout.strip(), f"control: the gate must refuse here. stderr: {proc.stderr}"
    return str(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"])


def test_control_the_gate_refuses_a_read_before_the_knowledge_base(tmp_path: Path) -> None:
    reason = _refusal(tmp_path, user=_bridge("https://council.example.test/mcp"))
    assert gate_refused(reason)


def test_the_refusal_names_the_bridge_address_it_was_given(tmp_path: Path) -> None:
    reason = _refusal(tmp_path, user=_bridge("https://council.example.test/mcp"))
    assert "https://council.example.test/mcp" in reason
    for stale in ("localhost:8090", "ai-council-mcp-server-1", "port 80", "docker logs"):
        assert stale not in reason, f"the refusal still describes the author's stand: {stale!r}"


def test_the_refusal_names_the_address_the_hooks_use_for_context(tmp_path: Path) -> None:
    """Context arriving with file reads is not evidence the tools work — the refusal says so,
    and names the road it arrives by, which on a remote install is the remote host."""
    # Two different hosts on purpose: were the API address a prefix of the MCP one, finding it
    # in the text would prove nothing.
    reason = _refusal(
        tmp_path, user=_bridge("https://mcp.example.test/mcp"), api_url="https://api.example.test",
    )
    assert "https://api.example.test" in reason


def test_a_direct_registration_is_named_as_it_is_written(tmp_path: Path) -> None:
    reason = _refusal(tmp_path, user=_direct("http://127.0.0.1:18090/mcp"))
    assert "http://127.0.0.1:18090/mcp" in reason


def test_a_project_registration_is_the_one_named(tmp_path: Path) -> None:
    """A `.mcp.json` defining ai-council overrides the user's registration (ADR-132), so the
    address a failing call went to is the project's."""
    reason = _refusal(
        tmp_path,
        user=_bridge("https://user-level.example.test/mcp"),
        project=_direct("https://project-level.example.test/mcp"),
    )
    assert "https://project-level.example.test/mcp" in reason
    assert "https://user-level.example.test/mcp" not in reason


def test_a_local_scope_registration_is_the_one_named(tmp_path: Path) -> None:
    """The client reads local scope before project and user, so that is where a failing call
    went."""
    reason = _refusal(
        tmp_path,
        user=_bridge("https://user-level.example.test/mcp"),
        local=_direct("https://local-level.example.test/mcp"),
    )
    assert "https://local-level.example.test/mcp" in reason
    assert "https://user-level.example.test/mcp" not in reason


def test_a_local_scope_registration_alone_is_a_registration(tmp_path: Path) -> None:
    """`claude mcp add` registers in local scope by default, and the gate read only user and
    project: a client set up that way was 'not registered', so the gate failed open for it and
    the rule it enforces was not enforced at all. `_refusal` asserts the refusal happened."""
    assert "https://local-only.example.test/mcp" in _refusal(
        tmp_path, local=_direct("https://local-only.example.test/mcp"),
    )


def test_a_project_file_above_the_checkout_is_the_one_named(tmp_path: Path) -> None:
    """ADR-132: a `.mcp.json` in ANY folder above the session stands in front of the user's
    bridge. Stale ones were written by an old installer, and naming the file is how the person
    finds it — `claude mcp get` does not show it."""
    reason = _refusal(
        tmp_path,
        user=_bridge("https://user-level.example.test/mcp"),
        above=_direct("https://stale.example.test/mcp"),
    )
    assert "https://stale.example.test/mcp" in reason
    assert str(tmp_path / ".mcp.json") in reason
    assert "https://user-level.example.test/mcp" not in reason


def test_no_credential_is_ever_printed(tmp_path: Path) -> None:
    for registration in (_bridge("https://a.example.test/mcp"), _direct("https://b.example.test/mcp")):
        case = tmp_path / uuid.uuid4().hex[:6]
        case.mkdir()
        assert SECRET not in _refusal(case, user=registration)


def test_a_credential_inside_the_url_is_not_printed_either(tmp_path: Path) -> None:
    """Only the scheme, host, port and path are said. A token in the query or a password in the
    userinfo is part of the URL, and printing 'the URL' would print it."""
    reason = _refusal(
        tmp_path, user=_direct(f"https://someone:{SECRET}@c.example.test:8443/mcp?token={SECRET}"),
    )
    assert "https://c.example.test:8443/mcp" in reason
    assert SECRET not in reason
