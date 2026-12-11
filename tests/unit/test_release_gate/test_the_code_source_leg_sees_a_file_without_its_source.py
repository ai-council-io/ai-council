"""Smoke leg 13b, driven offline: each of its markers is seen red on the break it exists for, and the
other one stays green.

The leg is sourced for real and talks HTTP to a stand-in gateway that answers `search` and
`entity-context` the way the real routes shape them, around the real fixture file the smoke analyses.
The first break is the one the owner found on 2026-11-19: a file arrives with no source and no start
line, while its method still arrives — so `code-source[file-whole]` must go red alone.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import textwrap
import threading
import urllib.parse
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "code-source-leg.sh"
FIXTURE_FILE = REPO / "scripts" / "internal" / "smoke-fixture" / "inventory" / "models.py"

PROJECT = "p-13b"
FILE = f"{PROJECT}::file/ai-council-smoke/inventory/models.py"
CLASS = f"{PROJECT}::python_class/ai-council-smoke.inventory.models.Item"
METHOD = f"{PROJECT}::python_function/ai-council-smoke.inventory.models.Item.needs_restock"

TEXT = FIXTURE_FILE.read_text(encoding="utf-8")
LINES = TEXT.splitlines()
#: Where the method stands in the fixture, read off the file rather than written down.
METHOD_START = next(i for i, line in enumerate(LINES, 1) if "def needs_restock(" in line)
METHOD_LINES = "\n".join(LINES[METHOD_START - 1:]) + "\n"


def _context(fqn: str, node_type: str, source: str | None, start: int | None, **extra: Any) -> dict[str, Any]:
    return {
        "entity": {"fqn": fqn, "name": fqn.rsplit(".", 1)[-1], "node_type": node_type, "properties": {},
                   "file_path": "ai-council-smoke/inventory/models.py", "start_line": start},
        "breadcrumb": [], "dependencies": [], "dependents": [], "children": [], "smells": [],
        "patterns": [], "conventions": [], "knowledge": [], "arch_group": None,
        "source_snippet": source,
        "source_total_lines": len((source or "").splitlines()),
        "source_truncated": False,
        **extra,
    }


def _healthy() -> dict[str, Any]:
    return {
        "search": {"results": [{"fqn": FILE, "name": "models.py", "node_type": "File"}], "total": 1},
        FILE: _context(FILE, "File", TEXT, 1,
                       children=[{"fqn": CLASS, "name": "Item", "node_type": "Class", "start_line": 7}]),
        CLASS: _context(CLASS, "Class", None, 7, children=[
            {"fqn": METHOD, "name": "needs_restock", "node_type": "Function", "start_line": METHOD_START},
        ]),
        METHOD: _context(METHOD, "Function", METHOD_LINES, METHOD_START),
    }


class _StandIn(BaseHTTPRequestHandler):
    answers: dict[str, Any] = {}
    #: The analysed tree, as the services would read it: the file's answer depends on it being there.
    tree: Path | None = None
    #: Whether the stand-in names why a file gone from disk has no source (the broken version: no).
    says_why: bool = True

    def _answer(self, fqn: str) -> Any:  # noqa: ANN401
        if fqn == FILE and self.tree is not None and not (self.tree / "inventory" / "models.py").exists():
            reason = "inventory/models.py is not on disk — it was moved or deleted" if self.says_why else None
            return _context(FILE, "File", None, 1, source_unavailable_reason=reason)
        return self.answers.get(fqn)

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path == f"/api/v1/projects/{PROJECT}/search":
            body: Any = self.answers["search"]
        else:
            body = self._answer(urllib.parse.unquote(path.split("/entity-context/", 1)[-1]))
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — the base class's name
        return


@pytest.fixture
def stand(tree: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    answers = _healthy()
    _StandIn.answers = answers
    _StandIn.tree = tree
    _StandIn.says_why = True
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StandIn)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", answers
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    analysed = tmp_path / "analysed"
    (analysed / "inventory").mkdir(parents=True)
    shutil.copy(FIXTURE_FILE, analysed / "inventory" / "models.py")
    return analysed


def _run(base: str, *, tree: Path | None, project: str = PROJECT, switch: str | None = None) -> str:
    """Source the real leg under the smoke's own shell options; return what it printed."""
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE={base}
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        smoke_curl() {{ curl "$@"; }}
        source {LEG}
        code_source_leg "{project}"
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if k not in {"SMOKE_REPO_HOST_PATH", "SMOKE_CODE_SOURCE_LEG"}}
    if tree is not None:
        environment["SMOKE_REPO_HOST_PATH"] = str(tree)
    if switch is not None:
        environment["SMOKE_CODE_SOURCE_LEG"] = switch
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_a_screen_that_shows_both_passes_both(stand: tuple[str, dict[str, Any]], tree: Path) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(stand[0], tree=tree)

    assert "PASS  code-source[file-whole]" in out, out
    assert "PASS  code-source[method-body]" in out, out
    assert "PASS  code-source[says-why]" in out, out
    assert "TOTALS pass=3 fail=0 warn=0" in out, out
    assert "exit=0" in out, out
    assert (tree / "inventory" / "models.py").read_text(encoding="utf-8") == TEXT, "the file is put back"
    assert not list(tree.rglob("*.13b-aside")), "nothing is left aside"


def test_a_file_gone_from_disk_with_no_reason_fails_says_why_alone(
    stand: tuple[str, dict[str, Any]], tree: Path,
) -> None:
    """The silence of 2026-11-19: no source and nothing saying why, so the screen drew nothing."""
    _StandIn.says_why = False

    out = _run(stand[0], tree=tree)

    assert "FAIL  code-source[says-why]" in out, out
    assert "no source and no reason" in out, out
    assert "PASS  code-source[file-whole]" in out, out
    assert "PASS  code-source[method-body]" in out, out
    assert (tree / "inventory" / "models.py").read_text(encoding="utf-8") == TEXT, "the file is put back"


def test_a_file_without_its_source_fails_the_file_alone(stand: tuple[str, dict[str, Any]], tree: Path) -> None:
    """The break of 2026-11-19: no start line for a file, so the gateway read nothing for it."""
    stand[1][FILE] = _context(FILE, "File", None, None, children=stand[1][FILE]["children"])

    out = _run(stand[0], tree=tree)

    assert "FAIL  code-source[file-whole]" in out, out
    assert "no source arrived" in out and "start_line=None" in out, "the red names what arrived"
    assert "PASS  code-source[method-body]" in out, out
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_file_cut_short_fails_the_file(stand: tuple[str, dict[str, Any]], tree: Path) -> None:
    # A viewer that stops at an arbitrary line looks like a short file (the 50-line cut of 2026-08-17).
    stand[1][FILE]["source_snippet"] = "\n".join(LINES[:10]) + "\n"

    out = _run(stand[0], tree=tree)

    assert "FAIL  code-source[file-whole]" in out, out
    assert "10 line(s) arrived" in out, out


def test_a_method_without_its_source_fails_the_method_alone(stand: tuple[str, dict[str, Any]], tree: Path) -> None:
    stand[1][METHOD] = _context(METHOD, "Function", None, METHOD_START)

    out = _run(stand[0], tree=tree)

    assert "FAIL  code-source[method-body]" in out, out
    assert "PASS  code-source[file-whole]" in out, out


def test_a_method_shown_as_its_class_fails_the_method(stand: tuple[str, dict[str, Any]], tree: Path) -> None:
    stand[1][METHOD]["source_snippet"] = "\n".join(LINES[6:]) + "\n"

    out = _run(stand[0], tree=tree)

    assert "FAIL  code-source[method-body]" in out, out
    assert "does not open with the method" in out, out


def test_a_project_without_the_file_judges_nothing_and_says_so(
    stand: tuple[str, dict[str, Any]], tree: Path,
) -> None:
    stand[1]["search"] = {"results": [], "total": 0}

    out = _run(stand[0], tree=tree)

    assert "UNVERIFIED" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out


def test_no_analysed_tree_on_this_host_is_a_declared_skip(stand: tuple[str, dict[str, Any]]) -> None:
    out = _run(stand[0], tree=None)

    assert "the analysed tree is not the carried fixture" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out


def test_switched_off_it_says_what_is_not_verified(stand: tuple[str, dict[str, Any]], tree: Path) -> None:
    out = _run(stand[0], tree=tree, switch="0")

    assert "SKIP  code-source leg (SMOKE_CODE_SOURCE_LEG=0)" in out, out
    assert "TOTALS pass=0 fail=0 warn=0" in out, out
