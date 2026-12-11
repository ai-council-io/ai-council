"""Smoke leg 16zzp, driven offline: green on a product whose unmeasured writes follow what their session read,
red on each way that can break, and red, one marker at a time, under the leg's own knob `SMOKE_ORIGIN_LINE_BREAK`
on the product that works.

The leg is sourced for real, builds its two sibling branches with real git, and talks through real curl and the
gate's real MCP session client (`smoke_mcp_open`, `smoke_mcp_session_call`). Only the stand is a stand-in, and its
decisions are the product's own functions: the lines a session's reads pull a new entry to are
`mcp_server.tools.origin_line.lines_of`, the hold and its lines are `unmeasured_write.placement_fields`, the receipt's
placement lines are `unmeasured_write.derived_line` / `receipt_lines`, and the judgement of a chosen line is
graph-service's `lifecycle._judge_choice`. What the stand writes itself — the receipts' frames and the move's two
lines — was copied from the live run of 2026-12-08 against the stand (HK-7.43, part 4v-3).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge.lifecycle import KnowledgeMoveRefused, _judge_choice
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.origin_line import ORIGIN, lines_of
from mcp_server.tools.unmeasured_write import derived_line, placement_fields, receipt_lines

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "origin-line-leg.sh"
PROJECT = "p-ol"
REPO_ID = "repo-ol"
DEFAULT = "main"

FOLLOWED = "origin-line[read-line-followed]"
HELD = "origin-line[held-between-lines]"
CHOSEN = "origin-line[choice-releases]"

#: The product's broken versions, one promise each ("works" is the product that keeps them all).
MODES = {
    "works",
    "origin-forgotten",        # the session's reads are not remembered: every unmeasured write goes to the default
    "one-line-not-followed",   # one line read, and the entry is still written as the project's
    "two-lines-take-first",    # two sibling lines read, and the entry is put on the first instead of held
    "choice-unjudged",         # any named line is taken, offered or not
    "choice-keeps-hold",       # the chosen line is taken and the hold is left on the entry
}


def _git_branches(repo: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(repo), "for-each-ref", "refs/heads", "--format=%(refname:short)"],
                         check=True, capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line]


@dataclass
class Stand:
    """The stand's store and sessions; `mode` names the one way it is broken."""

    host: Path
    mode: str = "works"
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    sessions: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)

    def branches(self) -> list[dict[str, Any]]:
        """The project's branch rows, as the gateway lists them: the default and two children cut from it."""
        return [{"name": name, "repo_id": REPO_ID, "is_default": "true" if name == DEFAULT else "false",
                 "parent": None if name == DEFAULT else DEFAULT} for name in _git_branches(self.host)]

    def new_entry(self, title: str, content: str, branches: list[str], **held: Any) -> str:  # noqa: ANN401
        fqn = f"{PROJECT}::knowledge/note/{uuid.uuid4().hex}"
        self.entries[fqn] = {"fqn": fqn, "title": title, "content": content, "branches": branches,
                             "held_reason": held.get("held_reason", ""), "held_lines": held.get("held_lines", [])}
        return fqn

    # ---- MCP tools ----

    def get_knowledge(self, session: str, args: dict[str, Any]) -> str:
        entry = self.entries[args["fqn"]]
        if self.mode != "origin-forgotten":
            self.sessions.setdefault(session, {})[entry["fqn"].rsplit("::", 1)[-1]] = tuple(entry["branches"])
        return (f'<knowledge_entry fqn="{entry["fqn"]}" type="note" format="markdown">\n'
                f'  <title>{entry["title"]}</title>\n  <content>{entry["content"]}</content>\n</knowledge_entry>')

    def store_knowledge(self, session: str, args: dict[str, Any]) -> str:
        origin = lines_of(self.sessions.get(session, {}), self.branches())
        resolution = AnchorResolution(anchors=[], branch_unknown=True, origin_lines=origin.lines,
                                      origin_entries=origin.evidence)
        if len(origin.lines) == 1 and self.mode != "one-line-not-followed" or (
                len(origin.lines) > 1 and self.mode == "two-lines-take-first"):
            resolution = replace(resolution, origin_lines=origin.lines[:1], branch_unknown=False,
                                 derived_branch=origin.lines[0], derived_source=ORIGIN)
        fields = placement_fields(resolution)
        branches = [resolution.derived_branch] if resolution.derived_branch else [DEFAULT]
        fqn = self.new_entry(args["title"], args["content"], branches, **fields)
        result = {"fqn": fqn, **{k: v for k, v in fields.items() if k in ("held_reason", "held_lines")}}
        placed = [derived_line(resolution)] if resolution.derived_branch else receipt_lines(resolution, result)
        return "\n".join([
            f'<knowledge_stored fqn="{fqn}" linked_count="0" upserted="false">',
            f'  "{args["title"]}" (note) stored in knowledge base.',
            f'  <branches count="{len(branches)}">{", ".join(branches)}</branches>',
            *placed,
            "</knowledge_stored>",
        ])

    def update_knowledge(self, _session: str, args: dict[str, Any]) -> str:
        entry, chosen = self.entries[args["fqn"]], args["choose_line"]
        if self.mode != "choice-unjudged":
            try:
                _judge_choice(entry, chosen, [BranchAnchor(repo_id=REPO_ID, branch=chosen)])
            except KnowledgeMoveRefused as refused:
                return f'<branch_not_moved fqn="{entry["fqn"]}" status="400">{refused}</branch_not_moved>'
        before, entry["branches"] = entry["branches"], [chosen]
        moved = (f'<branch_moved fqn="{entry["fqn"]}" from="{", ".join(before)}" to="{chosen}">Readers on {chosen} '
                 f'see it now; readers on {", ".join(before)} no longer do.</branch_moved>')
        if self.mode == "choice-keeps-hold":
            return moved
        entry["held_reason"], entry["held_lines"] = "", []
        return (moved + f'\n<hold_released fqn="{entry["fqn"]}">The line you chose is established: hooks deliver '
                "the entry and listings show it as knowledge of that branch.</hold_released>")


class _Handler(BaseHTTPRequestHandler):
    stand: Stand

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's parameter name
        return

    def _answer(self, code: int, body: object, headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
        path = unquote(urlparse(self.path).path)
        if path.endswith(f"/projects/{PROJECT}/branches"):
            self._answer(200, {"branches": self.stand.branches()})
            return
        prefix = f"/api/v1/projects/{PROJECT}/knowledge/"
        entry = self.stand.entries.get(path[len(prefix):]) if path.startswith(prefix) else None
        self._answer(200 if entry else 404, entry or {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
        path, body = unquote(urlparse(self.path).path), self._body()
        if path == "/mcp":
            self._mcp(body)
        elif path.endswith("/api/v1/projects"):
            self._answer(201, {"id": PROJECT})
        elif path.endswith("/branches/sync"):
            self._answer(200, {"run_id": "run-1", "still_running": False, "errors": [], "refused": []})
        elif path.endswith(f"/projects/{PROJECT}/knowledge"):
            branch = body["anchors"][0]["branch"]
            self._answer(201, {"fqn": self.stand.new_entry(body["title"], body["content"], [branch])})
        else:
            self._answer(404, {"detail": "Not Found"})

    def _mcp(self, body: dict[str, Any]) -> None:
        if body.get("method") == "initialize":
            session = uuid.uuid4().hex
            self.stand.sessions[session] = {}
            self._answer(200, {"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-11-25"}},
                         {"Mcp-Session-Id": session})
            return
        if body.get("method") != "tools/call":
            self._answer(202, None)
            return
        session = self.headers.get("Mcp-Session-Id") or ""
        params = body["params"]
        text = getattr(self.stand, params["name"])(session, params["arguments"])
        self._answer(200, {"jsonrpc": "2.0", "id": body["id"],
                           "result": {"content": [{"type": "text", "text": text}]}})


@pytest.fixture
def stand(tmp_path: Path) -> Iterator[tuple[Stand, str]]:
    host = tmp_path / "host"
    host.mkdir()
    the_stand = Stand(host=host)
    handler = type("Handler", (_Handler,), {"stand": the_stand})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield the_stand, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _run(stand: tuple[Stand, str], mode: str = "works", *, env: dict[str, str] | None = None) -> str:
    """Source the real leg against the stand; return what it printed."""
    the_stand, base = stand
    assert mode in MODES
    the_stand.mode = mode
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""; BASE={base}; TOKEN="${{LEG_TOKEN-token}}"
        c() {{ shift; echo "$*"; }}
        smoke_curl() {{ curl "$@"; }}
        source {LEG}
        smoke_own_project() {{ echo "OWNED $1 $2"; }}
        origin_line_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    environment.update({
        "SMOKE_ORIGIN_LINE_HOST_PATH": str(the_stand.host), "SMOKE_ORIGIN_LINE_REPO_PATH": "/projects/ol",
        "SMOKE_ORIGIN_LINE_POLL": "0", "SMOKE_MCP_URL": f"{base}/mcp",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    })
    environment.update(env or {})
    proc = subprocess.run(["bash", "-c", driver], cwd=str(REPO), env=environment,
                          capture_output=True, text=True, timeout=120, check=False)
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def _verdicts(out: str) -> dict[str, str]:
    return {m.group(2): m.group(1) for m in re.finditer(r"(PASS|FAIL|WARN)\s+(origin-line\[[a-z-]+\])", out)}


def test_a_product_that_follows_what_its_session_read_passes_every_marker(stand: tuple[Stand, str]) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(stand)

    assert _verdicts(out) == {FOLLOWED: "PASS", HELD: "PASS", CHOSEN: "PASS"}, out
    assert "TOTALS pass=3 fail=0 warn=0" in out, out
    assert "OWNED p-ol smoke-origin-line-" in out, "the project the leg makes is owned until it is gone"
    assert "exit=0" in out, out


def test_a_session_that_remembers_nothing_fails_both_reading_markers(stand: tuple[Stand, str]) -> None:
    """The memory on the connection is what both promises stand on; with it gone there is no hold to choose for."""
    out = _run(stand, "origin-forgotten")

    assert "FAIL  origin-line[read-line-followed]" in out, out
    assert "FAIL  origin-line[held-between-lines]" in out, out
    assert "WARN  origin-line[choice-releases] — not judged" in out, out
    assert "exit=0" in out, "a red marker must not end the gate"


def test_one_line_read_and_not_followed_fails_its_own_marker(stand: tuple[Stand, str]) -> None:
    out = _run(stand, "one-line-not-followed")

    assert _verdicts(out) == {FOLLOWED: "FAIL", HELD: "PASS", CHOSEN: "PASS"}, out
    assert "FAIL  origin-line[read-line-followed]" in out, out
    assert "was not placed there by origin (stored 'main||')" in out, out


def test_two_sibling_lines_placed_on_the_first_fail_the_hold_marker(stand: tuple[Stand, str]) -> None:
    """A conclusion from two lines put on one of them by the product's guess, not the agent's choice."""
    out = _run(stand, "two-lines-take-first")

    assert _verdicts(out) == {FOLLOWED: "PASS", HELD: "FAIL", CHOSEN: "WARN"}, out
    assert "FAIL  origin-line[held-between-lines]" in out, out
    assert "stored 'smoke/origin-x||'" in out, out


def test_a_choice_nobody_judges_fails_the_choice_marker(stand: tuple[Stand, str]) -> None:
    """A line the hold never offered must be refused; taking it is the freely named branch ADR-132 forbids."""
    out = _run(stand, "choice-unjudged")

    assert _verdicts(out) == {FOLLOWED: "PASS", HELD: "PASS", CHOSEN: "FAIL"}, out
    assert "FAIL  origin-line[choice-releases]" in out, out
    assert "choosing main, a line the hold never offered, changed the entry" in out, out


def test_a_choice_that_keeps_the_hold_fails_the_choice_marker(stand: tuple[Stand, str]) -> None:
    out = _run(stand, "choice-keeps-hold")

    assert _verdicts(out) == {FOLLOWED: "PASS", HELD: "PASS", CHOSEN: "FAIL"}, out
    assert "FAIL  origin-line[choice-releases]" in out, out
    assert "did not place the entry on smoke/origin-x and release it" in out, out


@pytest.mark.parametrize(
    ("word", "marker"),
    [("read-line-followed", FOLLOWED), ("held-between-lines", HELD), ("choice-releases", CHOSEN)],
)
def test_the_leg_s_knob_reddens_exactly_its_marker_on_the_working_product(
        stand: tuple[Stand, str], word: str, marker: str) -> None:
    """The knob changes the question, never the product: each word reddens its own marker and no other."""
    out = _run(stand, env={"SMOKE_ORIGIN_LINE_BREAK": word})

    verdicts = _verdicts(out)
    assert verdicts[marker] == "FAIL", out
    assert all(v != "FAIL" for k, v in verdicts.items() if k != marker), out
    assert "exit=0" in out, out


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"SMOKE_ORIGIN_LINE_LEG": "0"}, "SKIP  origin-line leg (SMOKE_ORIGIN_LINE_LEG=0)"),
        ({"SMOKE_ORIGIN_LINE_HOST_PATH": ""}, "SMOKE_ORIGIN_LINE_HOST_PATH is unset"),
        ({"LEG_TOKEN": ""}, "no MCP endpoint (SMOKE_MCP_URL) or no token"),
    ],
    ids=["switched-off", "no-host-side", "no-token"],
)
def test_a_leg_that_cannot_run_says_so_and_asserts_nothing(
        stand: tuple[Stand, str], env: dict[str, str], said: str) -> None:
    out = _run(stand, env=env)

    assert said in out, out
    assert "TOTALS pass=0 fail=0 warn=0" in out, out


def test_a_directory_that_holds_something_is_refused_not_cleared(stand: tuple[Stand, str]) -> None:
    keep = stand[0].host / "somebody's.txt"
    keep.write_text("kept", encoding="utf-8")

    out = _run(stand)

    assert "FAIL  origin-line[read-line-followed] — " in out, out
    assert "is not an empty directory" in out, out
    assert keep.read_text(encoding="utf-8") == "kept"
