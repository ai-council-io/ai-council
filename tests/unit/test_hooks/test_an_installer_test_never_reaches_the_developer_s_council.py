"""An installer run by the tests reaches no Council of the developer who runs them.

The tests run inside a developer's session, and Claude Code hands that session the developer's own
``AI_COUNCIL_URL`` and ``AI_COUNCIL_API_TOKEN`` (``env`` of ``~/.claude/settings.json``). An installer
started with that environment reports the computer to that Council under that key (HK-7.4,
``report-machine.sh``) and writes the key into the throwaway HOME. Measured 2026-11-18: twelve
computers appeared under the developer's account on the stand while the installer tests ran.

What it does not see: harnesses that do not build their environment with ``_machine_env``.
"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_install_hooks import _install_against

#: The installer tests' stand-in for MCP, found by pytest under this name.
fake_mcp = _installer_tests.fake_mcp
DEVELOPERS_KEY = "aic_the_developers_own_key"


@pytest.fixture()
def developers_council() -> Iterator[tuple[str, list[str]]]:
    """A Council that records every request it gets; (its address, the requests)."""
    heard: list[str] = []

    class Council(BaseHTTPRequestHandler):
        def _record(self) -> None:
            heard.append(f"{self.command} {self.path}")
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = do_PUT = do_POST = do_DELETE = _record  # noqa: N815 — stdlib naming

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Council)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", heard
    finally:
        server.shutdown()


def test_an_install_under_test_tells_the_developer_s_council_nothing(
    tmp_path: Path, fake_mcp: str, developers_council: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    address, heard = developers_council
    monkeypatch.setenv("AI_COUNCIL_URL", address)
    monkeypatch.setenv("AI_COUNCIL_API_TOKEN", DEVELOPERS_KEY)
    home, result = _install_against(tmp_path, fake_mcp)

    assert heard == [], f"the installer under test reached the developer's Council: {heard}"
    written = "".join(p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("*")
                      if p.is_file() and not p.is_symlink() and p.stat().st_size < 1_000_000)
    assert DEVELOPERS_KEY not in written, "the developer's key travelled into the throwaway HOME"
    assert "Council was not told about this computer" in result.stdout + result.stderr, \
        "control: the install got as far as reporting, and said it had no key to report with"
