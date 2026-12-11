"""The installation leaves the service user's Claude Code wired to Council, on an install and on an upgrade.

Until 2026-11-02 the installer put `claude` on the server and stopped there: the chat, which copies
its hooks out of the service user's `~/.claude/settings.json`, found nothing to copy, and a person
running `claude` as that user had neither hooks nor MCP. Nothing said so, and `--verify` did not ask.

The real `scripts/install-hooks.sh` runs here against a stand-in for Council that serves the real
hook archive, in a throwaway HOME. Only `sudo` and `compose` are replaced, because the first needs
root and the second a stack. The stand-in answers `initialize` on `/mcp` with 200 whoever asks, as
the real server does (measured 2026-11-03: 200 with no key at all), so a check that trusted that
answer about the key would stay green here and be seen wrong.

WHAT TURNS THESE RED: `ensure-key` minting when the stored key still works, or keeping a
token that is not a key; `check-service` reading a file's presence instead of asking the gateway.

WHAT THIS DOES NOT SEE: the real `sudo`, the real client's `claude mcp add`, and an upgrade across
two real releases. Those belong to the multipass run recorded in the knowledge base. Whether the
offline bundle's installer calls the wiring on both of its paths is checked with the bundle.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from council_agent.hooks_package import MARKER, PROGRAM_DIR

from tests.council_hooks_program import for_this_machine, program, stage_builds
from tests.unit.test_hooks.test_hook_discipline import _registrations

REPO = Path(__file__).resolve().parents[3]
HELPER = REPO / "scripts" / "claude_wiring.py"
SESSION = "operator-session"
NEW_KEY = "aic_minted_by_the_installer"
OLD_KEY = "aic_the_key_already_stored"
TOKEN_NOT_A_KEY = "eyJhbGciOiJIUzI1NiJ9.dialog.token"
PLANTED = {"ANTHROPIC_BASE_URL": "https://llm.example.com", "ANTHROPIC_AUTH_TOKEN": "gateway-token"}


def _archive(tmp: Path, *, extra: str = "", builds: bool = True) -> Path:
    """The archive as `ui/Dockerfile` builds it; `extra` makes a second release of it. This
    machine's build of the hook program is the real one, the other platforms' stand-ins."""
    stage = tmp / f"stage{len(extra)}{'' if builds else '-no-builds'}"
    (stage / "ai-council-conventions").parent.mkdir(parents=True, exist_ok=True)
    for package in ("ai-council-conventions",):
        subprocess.run(
            ["cp", "-r", str(REPO / "scripts" / "hooks" / package), str(stage / package)], check=True,
        )
    subprocess.run(["cp", str(REPO / "scripts" / "install-hooks.sh"), str(stage)], check=True)
    if extra:
        (stage / "ai-council-conventions" / "release-marker.txt").write_text(extra, encoding="utf-8")
    members = ["ai-council-conventions", "install-hooks.sh"]
    if builds:
        stage_builds(stage, for_this_machine(program()))
        members.append("ai-council-builds")
    out = stage.with_suffix(".tar.gz")
    subprocess.run(["tar", "czf", str(out), "--exclude=__pycache__", "-C", str(stage), *members], check=True)
    return out


@dataclass
class _Council:
    """What the installer and the hooks ask of Council, with the product's rules."""

    archive: Path
    keys: set[str] = field(default_factory=set)
    minted: list[str] = field(default_factory=list)
    serves_archive: bool = True
    mint_refused: bool = False
    probe_status: int = 0
    mcp_status: int = 200


class _Handler(BaseHTTPRequestHandler):
    council: _Council

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        return

    def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self) -> str:
        return self.headers.get("Authorization", "").removeprefix("Bearer ")

    def do_GET(self) -> None:  # noqa: N802 — http.server's name
        path = self.path.split("?")[0]
        council = self.council
        if path == "/api/v1/projects" and council.probe_status:
            self._send(council.probe_status, b'{"detail":"upstream unavailable"}')
        elif path == "/api/v1/projects":
            status = 200 if self._auth() in council.keys else 401
            self._send(status, b"[]" if status == 200 else b'{"detail":"Invalid token"}')
        elif path == "/install-hooks.sh":
            self._send(200, (REPO / "scripts" / "install-hooks.sh").read_bytes(), "text/plain")
        elif path == "/agent/ai-council-hooks.tar.gz" and council.serves_archive:
            self._send(200, council.archive.read_bytes(), "application/gzip")
        elif path == "/agent/ai-council-hooks.tar.gz.sha256" and council.serves_archive:
            self._send(200, hashlib.sha256(council.archive.read_bytes()).hexdigest().encode(), "text/plain")
        else:
            self._send(404, b'{"detail":"not found"}')

    def do_POST(self) -> None:  # noqa: N802 — http.server's name
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        path = self.path.split("?")[0]
        if path == "/mcp" and self.council.mcp_status != 200:  # noqa: PLR2004 — the healthy answer
            self._send(self.council.mcp_status, b"<html>bad gateway</html>", "text/html")
        elif path == "/mcp":
            # Answers whoever asks, as the real server does: `initialize` proves the address only.
            ident = json.loads(raw or b"{}").get("id", 0)
            self._send(200, json.dumps({"jsonrpc": "2.0", "id": ident, "result": {}}).encode())
        elif path == "/api/v1/profile/api-keys" and self._auth() == SESSION and not self.council.mint_refused:
            self.council.minted.append(self.path)
            self.council.keys.add(NEW_KEY)
            self._send(201, json.dumps({"id": "k", "name": "n", "key_prefix": "aic_", "raw_key": NEW_KEY}).encode())
        else:
            self._send(401, b'{"detail":"Invalid token"}')


@pytest.fixture
def council(tmp_path: Path) -> Iterator[tuple[_Council, str]]:
    state = _Council(archive=_archive(tmp_path))
    handler = type("H", (_Handler,), {"council": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _helper(*args: str, session: str = "") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "AIC_SESSION_TOKEN": session}
    return subprocess.run(
        ["python3", str(HELPER), *args],
        capture_output=True, text=True, check=False, timeout=60, env=env,
    )


def _plant_settings(home: Path, **env: str) -> None:
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps({
        "env": {**PLANTED, **env},
        "permissions": {"allow": ["Bash(ls:*)"]},
    }), encoding="utf-8")


class TestTheKey:
    def test_a_working_key_is_kept_and_nothing_is_minted(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        state.keys.add(OLD_KEY)
        _plant_settings(tmp_path, AI_COUNCIL_API_TOKEN=OLD_KEY)
        proc = _helper("ensure-key", "--home", str(tmp_path), "--council", origin, session=SESSION)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == OLD_KEY
        assert not state.minted

    def test_no_key_is_minted_through_the_route_that_keeps_the_others(
        self, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        proc = _helper("ensure-key", "--home", str(tmp_path), "--council", origin, session=SESSION)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == NEW_KEY
        assert len(state.minted) == 1
        assert "regenerate" not in state.minted[0], "regenerate revokes every key the administrator holds"

    def test_a_rejected_key_is_replaced(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        _plant_settings(tmp_path, AI_COUNCIL_API_TOKEN=OLD_KEY)
        proc = _helper("ensure-key", "--home", str(tmp_path), "--council", origin, session=SESSION)
        assert proc.stdout.strip() == NEW_KEY
        assert len(state.minted) == 1

    def test_a_gateway_that_cannot_judge_mints_nothing(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        """A 5xx says nothing about the key. Read as a refusal, an upgrade landing on a restarting
        gateway would mint a key on every run and leave the old ones behind."""
        state, origin = council
        state.keys.add(OLD_KEY)
        state.probe_status = 502
        _plant_settings(tmp_path, AI_COUNCIL_API_TOKEN=OLD_KEY)
        proc = _helper(
            "ensure-key", "--home", str(tmp_path), "--council", origin, "--ready-timeout", "0", session=SESSION,
        )
        assert proc.returncode == 3, proc.stdout + proc.stderr
        assert "could not judge" in proc.stderr
        assert not proc.stdout.strip()
        assert not state.minted

    def test_a_token_that_is_not_a_key_is_replaced_even_if_it_still_works(
        self, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        """A chat's short-lived token that reached the settings: accepted now, dead in two hours."""
        state, origin = council
        state.keys.add(TOKEN_NOT_A_KEY)
        _plant_settings(tmp_path, AI_COUNCIL_API_TOKEN=TOKEN_NOT_A_KEY)
        proc = _helper("ensure-key", "--home", str(tmp_path), "--council", origin, session=SESSION)
        assert proc.stdout.strip() == NEW_KEY

    def test_no_session_and_nothing_to_keep_names_what_is_missing(
        self, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        proc = _helper("ensure-key", "--home", str(tmp_path), "--council", council[1], "--ready-timeout", "0")
        assert proc.returncode == 2
        assert not proc.stdout.strip()
        assert "AIC_SESSION_TOKEN" in proc.stderr

    def test_a_key_is_never_printed_to_the_error_stream(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        proc = _helper("ensure-key", "--home", str(tmp_path), "--council", council[1], session=SESSION)
        assert NEW_KEY not in proc.stderr


class TestTheAgentCheck:
    """The agent's hooks are registered per task and it owns its package, so this reads its marker."""

    def _home(self, tmp_path: Path, digest: str) -> Path:
        home = tmp_path / "agent-home"
        hooks = home / ".claude" / "hooks"
        (hooks / "ai-council-conventions").mkdir(parents=True)
        (hooks / "ai-council-conventions" / "context.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (hooks / "ai-council-bin").mkdir()
        shutil.copy2(program(), hooks / "ai-council-bin" / "council-hooks")
        (hooks / MARKER).write_text(digest + "\n", encoding="utf-8")
        (home / "mcp.json").write_text(json.dumps({"mcpServers": {"ai-council": {
            "type": "http", "url": "http://x/mcp", "headers": {"Authorization": "Bearer jwt"},
        }}}), encoding="utf-8")
        return home

    def _check(self, home: Path, origin: str, *extra: str) -> subprocess.CompletedProcess[str]:
        return _helper("check-agent", "--home", str(home), "--council", origin, *extra)

    def _digest(self, council: _Council) -> str:
        return hashlib.sha256(council.archive.read_bytes()).hexdigest()

    def test_a_package_equal_to_what_council_serves_is_clean(
        self, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        proc = self._check(self._home(tmp_path, self._digest(council[0])), council[1])
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_an_older_package_is_named(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        proc = self._check(self._home(tmp_path, "0" * 64), council[1])
        assert proc.returncode == 1
        assert "hook package" in proc.stdout

    def test_a_marker_outliving_its_package_is_named(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        home = self._home(tmp_path, self._digest(council[0]))
        shutil.rmtree(home / ".claude/hooks/ai-council-conventions")
        assert self._check(home, council[1]).returncode == 1

    def test_no_hook_program_is_named_and_points_at_the_agent_s_log(
        self, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        home = self._home(tmp_path, self._digest(council[0]))
        shutil.rmtree(home / ".claude/hooks/ai-council-bin")
        proc = self._check(home, council[1])
        assert proc.returncode == 1
        assert "the hook program is not in place" in proc.stdout and "agent's log" in proc.stdout

    def test_a_hook_program_that_does_not_answer_is_named(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        home = self._home(tmp_path, self._digest(council[0]))
        (home / ".claude/hooks/ai-council-bin/council-hooks").write_text("#!/bin/sh\nexit 4\n", encoding="utf-8")
        proc = self._check(home, council[1])
        assert proc.returncode == 1
        assert "answered 'version' with exit 4" in proc.stdout

    def test_mcp_without_a_credential_is_named(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        home = self._home(tmp_path, self._digest(council[0]))
        bare = {"mcpServers": {"ai-council": {"url": "http://x"}}}
        (home / "mcp.json").write_text(json.dumps(bare), encoding="utf-8")
        proc = self._check(home, council[1])
        assert proc.returncode == 1
        assert "credential" in proc.stdout

    def test_a_council_that_cannot_answer_is_not_a_clean_bill(
        self, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        proc = self._check(self._home(tmp_path, self._digest(council[0])), "http://127.0.0.1:1")
        assert proc.returncode == 1

    def test_the_wait_lets_a_starting_agent_finish(self, tmp_path: Path, council: tuple[_Council, str]) -> None:
        """The agent takes its package just after it starts, while `--verify` is already reading."""
        digest = self._digest(council[0])
        home = self._home(tmp_path, "0" * 64)
        timer = threading.Timer(0.5, lambda: (home / ".claude/hooks" / MARKER).write_text(digest, encoding="utf-8"))
        timer.start()
        try:
            assert self._check(home, council[1], "--wait", "20").returncode == 0
        finally:
            timer.cancel()


class TestTheHelperAgreesWithItsNeighbours:
    @staticmethod
    def _helper_module() -> dict:
        sys.path.insert(0, str(HELPER.parent))
        try:
            return runpy.run_path(str(HELPER))
        finally:
            sys.path.remove(str(HELPER.parent))

    def test_the_marker_is_the_one_the_agent_writes(self) -> None:
        assert self._helper_module()["AGENT_PACKAGE_MARKER"] == MARKER

    def test_the_program_is_where_both_installers_put_it(self) -> None:
        installer = (REPO / "scripts" / "install-hooks.sh").read_text(encoding="utf-8")
        placed = re.search(r'^PROGRAM_DIR="\$HOOKS_DIR/([^"]+)"$', installer, re.M)
        assert placed, "install-hooks.sh no longer names PROGRAM_DIR"
        expected = Path(placed.group(1)) / "council-hooks"
        assert self._helper_module()["PROGRAM"] == expected
        assert Path(PROGRAM_DIR) / "council-hooks" == expected

    def test_every_required_hook_is_registered_by_the_installer(self) -> None:
        """A renamed hook must fail here, not read as "not wired" on every installation."""
        table = {(reg.event, " ".join((reg.path.name, *reg.args))) for reg in _registrations()}
        for required in self._helper_module()["REQUIRED_HOOKS"]:
            assert required in table, f"{required} is not in HOOK_DEFS"


def test_the_check_reads_a_hook_on_the_program_with_its_args() -> None:
    """HK-D7: a hook on the program is registered as `command` + `args`. The check reads every
    registration as one line, either form — a list of args, none, or a value that is not a list."""
    read = TestTheHelperAgreesWithItsNeighbours._helper_module()["_hook_commands"]
    hooks = {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": "/h/ai-council-bin/council-hooks",
         "args": ["--agent", "claude-code", "update-notice"]},
        {"type": "command", "command": "/h/ai-council-conventions/doc-reminder.sh"},
        {"type": "command", "command": "/h/other.sh", "args": None},
    ]}]}
    assert read(hooks, "UserPromptSubmit") == [
        "/h/ai-council-bin/council-hooks --agent claude-code update-notice",
        "/h/ai-council-conventions/doc-reminder.sh",
        "/h/other.sh",
    ]


def _wired_home(tmp_path: Path, *, with_context: bool) -> Path:
    """A home whose settings register the required hooks as the installer writes them."""
    home = tmp_path / "home"
    package = home / ".claude/hooks/ai-council-conventions"
    package.mkdir(parents=True)
    hooks: dict[str, list[dict[str, object]]] = {}
    for event, name in TestTheHelperAgreesWithItsNeighbours._helper_module()["REQUIRED_HOOKS"]:
        program, _, subcommand = name.partition(" ")
        if subcommand:
            if not with_context:
                continue
            entry = {"type": "command", "command": str(home / ".claude/hooks/ai-council-bin" / program),
                     "args": ["--agent", "claude-code", subcommand]}
        else:
            (package / name).write_text("#!/bin/sh\n", encoding="utf-8")
            entry = {"type": "command", "command": str(package / name)}
        hooks.setdefault(event, []).append({"matcher": "", "hooks": [entry]})
    (home / ".claude/settings.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    return home


def test_the_hooks_on_the_program_count_as_wired(tmp_path: Path) -> None:
    """HK-3.2: the context and delivery hooks are `council-hooks --agent claude-code <subcommand>`; the
    check knows each by that registration, asks the package for no script of theirs, and names each
    one that is missing."""
    helper = TestTheHelperAgreesWithItsNeighbours._helper_module()
    on_program = [(event, name) for event, name in helper["REQUIRED_HOOKS"] if " " in name]
    assert {name for _, name in on_program} >= {"council-hooks context", "council-hooks deliver-to-agent"}, (
        "control: both hooks on the program are required")
    problems = helper["_hook_problems"]
    assert problems(_wired_home(tmp_path / "a", with_context=True)) == []
    missing = problems(_wired_home(tmp_path / "b", with_context=False))
    settings = tmp_path / "b" / "home" / ".claude" / "settings.json"
    assert missing == [f"{name} is not registered for {event} in {settings}" for event, name in on_program]
