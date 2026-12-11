"""A computer tells Council what its hooks install left (HK-7.4, HK-D11): `council-hooks report-machine`.

One PUT to ``/api/v1/profile/machines/<id>`` under the person's key: the computer is a random id
kept in the hooks root, never its name; the problems are the sentences `council-hooks install-status`
gives the person; the agents are what the installer recorded. Without a key, or when
Council refuses, it says so and exits 1 — the installer prints that line, the self-update keeps it.
The server stand-in answers like the real route: 200 with a body, or the refusal it was told to give.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env


class _Council:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []
        self.answer = 200


@pytest.fixture
def council() -> Iterator[tuple[str, _Council]]:
    seen = _Council()

    class Route(BaseHTTPRequestHandler):
        def do_PUT(self) -> None:  # noqa: N802 — http.server's name
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.puts.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": json.loads(body)})
            self.send_response(seen.answer)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"machine": {}, "first_report": true}' if seen.answer == 200 else b'{"detail": "no"}')

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — http.server's name
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Route)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()


def _computer(tmp_path: Path, *, program: str = "linux-x86_64", settings_env: dict[str, str] | None = None) -> Path:
    home = tmp_path / "home"
    hooks = home / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    state = {"mode": "download", "version": "c" * 64, "program": program,
             "built_at": "2026-12-10T20:27:00Z", "working_copy": "", "program_stale": False}
    (hooks / ".ai-council-hooks-state.json").write_text(json.dumps(state))
    (hooks / ".self-update-status").write_text("last_run=2026-11-18T08:00:00Z verdict=up-to-date version=cccc\n")
    (hooks / ".ai-council-install-report.json").write_text(json.dumps({"agents": [
        {"id": "claude-code", "name": "Claude Code", "installed": ["hooks", "mcp", "skill"],
         "missing": ["rules: not installed yet"], "not_checked_live": []},
        {"id": "cursor", "name": "Cursor", "installed": ["hooks", "mcp"], "missing": [],
         "not_checked_live": ["hooks: built from Cursor's documentation"]},
    ]}))
    if settings_env is not None:
        (home / ".claude" / "settings.json").write_text(json.dumps({"env": settings_env}))
    return home


def _report(home: Path, **env: str) -> subprocess.CompletedProcess[str]:
    run_env = {"PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8", **hook_isolation_env(), **env}
    return subprocess.run(  # noqa: S603
        [str(program()), "report-machine"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
        env=run_env, timeout=30, check=False,
    )


def test_a_report_names_the_computer_by_its_own_id_and_carries_what_the_install_left(
    tmp_path: Path, council: tuple[str, _Council],
) -> None:
    url, seen = council
    home = _computer(tmp_path)
    refused = "Codex runs without Council's skill — the install could not write it: read-only"
    (home / ".claude" / "hooks" / ".ai-council-install-refused").write_text(refused + "\n")

    first = _report(home, AI_COUNCIL_URL=url, AI_COUNCIL_API_TOKEN="aic_from_the_installer")
    again = _report(home, AI_COUNCIL_URL=url, AI_COUNCIL_API_TOKEN="aic_from_the_installer")

    assert (first.returncode, again.returncode) == (0, 0), first.stderr + again.stderr
    machine_id = (home / ".claude" / "hooks" / ".ai-council-machine-id").read_text().strip()
    assert [p["path"] for p in seen.puts] == [f"/api/v1/profile/machines/{machine_id}"] * 2, "one id, kept"
    put = seen.puts[0]
    assert put["auth"] == "Bearer aic_from_the_installer"
    body = put["body"]
    assert body["platform"] == f"{os.uname().sysname} {os.uname().machine}"
    assert body["program"] == "linux-x86_64" and body["council_version"] == "c" * 64
    # Which build of the program computed them (HK-7.50): a number from an older program has to be
    # readable as one, so the build and its checkout go with every report.
    assert (body["built_at"], body["working_copy"], body["program_stale"]) == (
        "2026-12-10T20:27:00Z", "", False)
    assert body["self_update"].startswith("last_run=") and "verdict=up-to-date" in body["self_update"]
    assert body["problems"] == [refused + "."], "the sentence the person reads in the session"
    assert body["agents"][0]["missing"] == ["rules: not installed yet"]
    assert body["agents"][1]["not_checked_live"] == ["hooks: built from Cursor's documentation"], (
        "a level not checked live (HK-D14) reaches Council as the installer recorded it")
    assert "Council knows this computer" in first.stderr


def test_without_a_key_in_the_environment_the_key_and_address_come_from_settings(
    tmp_path: Path, council: tuple[str, _Council],
) -> None:
    url, seen = council
    home = _computer(tmp_path, settings_env={"AI_COUNCIL_URL": url, "AI_COUNCIL_API_TOKEN": "aic_in_settings"})

    result = _report(home)

    assert result.returncode == 0, result.stderr
    assert [p["auth"] for p in seen.puts] == ["Bearer aic_in_settings"]
    assert seen.puts[0]["body"]["problems"] == []


def test_without_any_key_nothing_is_sent_and_it_says_so(tmp_path: Path, council: tuple[str, _Council]) -> None:
    url, seen = council
    result = _report(_computer(tmp_path), AI_COUNCIL_URL=url)
    assert result.returncode == 1
    assert seen.puts == []
    assert "no API key" in result.stderr, result.stderr


def test_a_refusal_is_named_with_councils_answer(tmp_path: Path, council: tuple[str, _Council]) -> None:
    url, seen = council
    seen.answer = 401
    result = _report(_computer(tmp_path), AI_COUNCIL_URL=url, AI_COUNCIL_API_TOKEN="aic_dead")
    assert result.returncode == 1
    assert "401" in result.stderr, result.stderr
