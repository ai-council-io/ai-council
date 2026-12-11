"""Smoke leg 17d must go red when a deletion or a clear leaves what it promised to take, or takes
what it promised to keep (ADR-180).

The REAL leg is ``source``-d under the smoke's ``set -euo pipefail``, with the REAL purge helpers of
``e2e-smoke.sh`` (``smoke_project_purge``, ``smoke_wait_purge``) cut out of the script by name, against
a scripted API (a stdlib HTTP server) and a stand-in ``docker`` whose cypher-shell answers the counts
the API's state implies. Only the transports are replaced.

The API speaks the gateway's shapes: 202 with ``{kind, workflow_id, started}``; ``purge`` and
``last_clear`` on the project; 404 once a deletion is done; archives listed with ``project_id`` and
``knowledge_entries``, the bundle downloadable.

## The cases

    healthy                  control — six PASS, nothing else
    clear-stopped            FAIL clear-finished, in the product's words
    no-receipt               FAIL clear-finished
    marks-nothing            FAIL clear-took-the-analysis — the mark is missing
    clear-leaves-marked      FAIL clear-took-the-analysis
    clear-takes-knowledge    FAIL clear-kept-knowledge
    delete-stuck             FAIL delete-finished
    overlay-left             FAIL nothing-left — the overlay phase off
    no-archive               FAIL knowledge-archived
    archive-without-entry    FAIL knowledge-archived — an archive whose bundle lost the entry
    no docker                WARN for the two graph assertions; the rest still judged
    a blind count            WARN: a read that saw nothing BEFORE the deletion proves nothing after
    switched off             SKIP, nothing asked
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "project-purge-leg.sh"
SMOKE = REPO / "scripts" / "internal" / "e2e-smoke.sh"
PID = "11111111-2222-3333-4444-555555555555"
FQN = f"{PID}::knowledge/note/purge-leg"

MARKERS = [
    "project-purge[clear-finished]",
    "project-purge[clear-took-the-analysis]",
    "project-purge[clear-kept-knowledge]",
    "project-purge[delete-finished]",
    "project-purge[nothing-left]",
    "project-purge[knowledge-archived]",
]

#: The red line each marker prints, spelled out: the smoke marker gate reads coverage from a literal
#: `"FAIL <marker>` in this directory, and an f-string is invisible to it.
_RED = {
    "project-purge[clear-finished]": "FAIL  project-purge[clear-finished]",
    "project-purge[clear-took-the-analysis]": "FAIL  project-purge[clear-took-the-analysis]",
    "project-purge[clear-kept-knowledge]": "FAIL  project-purge[clear-kept-knowledge]",
    "project-purge[delete-finished]": "FAIL  project-purge[delete-finished]",
    "project-purge[nothing-left]": "FAIL  project-purge[nothing-left]",
    "project-purge[knowledge-archived]": "FAIL  project-purge[knowledge-archived]",
}

_API = r'''
import json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT, STATE, MODE, PID = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
FQN = PID + "::knowledge/note/purge-leg"
LOCK = threading.Lock()


def load():
    with open(STATE) as fh:
        return json.load(fh)


def save(st):
    with open(STATE, "w") as fh:
        json.dump(st, fh)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _answer(self, code, payload=None):
        body = json.dumps(payload if payload is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self._body()
        with LOCK:
            st = load()
            if self.path == "/api/v1/projects":
                st["name"] = body.get("name")
                save(st)
                return self._answer(201, {"id": PID, "name": body.get("name")})
            if self.path == "/api/v1/analysis":
                st["marked"] = 0 if MODE == "marks-nothing" else 12
                # The analysis marks what it writes; five more nodes carry the id and no mark.
                st["everything"] = st["marked"] + 5
                save(st)
                return self._answer(200, {"job_id": "job-1", "status": "PENDING"})
            if self.path == "/api/v1/projects/" + PID + "/knowledge":
                st["title"] = body.get("title")
                st["knowledge"] = True
                st["everything"] += 1
                save(st)
                return self._answer(201, {"fqn": FQN})
            if self.path == "/api/v1/projects/" + PID + "/clear-data":
                error = None
                if MODE == "clear-stopped":
                    error = "Deleting the project's graph data did not finish: graph-service timed out"
                st["purge"] = {"kind": "clear", "requested_at": None, "requested_by": "admin", "error": error}
                st["polls"] = 0
                save(st)
                return self._answer(
                    202, {"kind": "clear", "workflow_id": "project-purge-clear-" + PID, "started": True},
                )
        return self._answer(404, {"detail": "unscripted"})

    def do_GET(self):
        with LOCK:
            st = load()
            if self.path == "/api/v1/analysis/job-1":
                return self._answer(200, {"job_id": "job-1", "status": "COMPLETED"})
            if self.path == "/api/v1/projects/" + PID:
                if st.get("deleted"):
                    if MODE == "delete-stuck":
                        return self._answer(200, {"id": PID, "purge": {
                            "kind": "delete", "requested_at": None, "requested_by": "admin", "error": None,
                        }})
                    return self._answer(404, {"detail": "Project not found: " + PID})
                purge = st.get("purge")
                if purge and purge["kind"] == "clear" and not purge.get("error"):
                    st["polls"] = st.get("polls", 0) + 1
                    if st["polls"] >= 2:
                        removed = st["marked"]
                        if MODE != "clear-leaves-marked":
                            st["everything"] -= st["marked"]
                            st["marked"] = 0
                        if MODE == "clear-takes-knowledge":
                            st["knowledge"] = False
                            st["everything"] -= 1
                        st["purge"] = None
                        if MODE != "no-receipt":
                            st["last_clear"] = {
                                "finished_at": "2026-09-28T14:02:00+00:00", "requested_by": "admin",
                                "nodes_deleted": removed, "nodes_kept": st["everything"],
                                "nodes_kept_authored": 1 if st.get("knowledge") else 0,
                                "points_deleted": 3,
                            }
                    save(st)
                return self._answer(200, {
                    "id": PID, "name": st.get("name"), "purge": st.get("purge"),
                    "last_clear": st.get("last_clear"),
                })
            if self.path == "/api/v1/projects/" + PID + "/knowledge/" + FQN:
                if st.get("knowledge"):
                    return self._answer(200, {"fqn": FQN, "title": st.get("title")})
                return self._answer(404, {"detail": "not found"})
            if self.path == "/api/v1/admin/project-archives":
                archives = []
                if st.get("deleted") and MODE != "no-archive":
                    archives = [{
                        "id": "arch-1", "project_id": PID, "project_name": st.get("name"),
                        "company_id": None, "archived_by": "admin", "reason": "delete",
                        "archived_at": "2026-09-28T14:05:00+00:00", "knowledge_entries": 1,
                        "conventions": 0, "bundle_bytes": 120,
                    }]
                return self._answer(200, {"archives": archives})
            if self.path == "/api/v1/admin/project-archives/arch-1/download":
                entries = [] if MODE == "archive-without-entry" else [{"title": st.get("title")}]
                return self._answer(200, {"format": "ai-council-knowledge", "knowledge_entries": entries})
        return self._answer(404, {"detail": "unscripted"})

    def do_DELETE(self):
        body = self._body()
        with LOCK:
            st = load()
            if self.path == "/api/v1/projects/" + PID and body.get("confirm_name") == st.get("name"):
                st["deleted"] = True
                st["everything"] = 1 if MODE == "overlay-left" else 0
                save(st)
                return self._answer(
                    202, {"kind": "delete", "workflow_id": "project-purge-delete-" + PID, "started": True},
                )
        return self._answer(400, {"detail": "confirm_name does not match the project name"})


server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
print("listening", flush=True)
server.serve_forever()
'''

_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
state_path = os.environ["FAKE_STATE"]
if args[:1] == ["ps"]:
    print(os.environ.get("FAKE_NEO4J_CID", ""))
    sys.exit(0)
if args[:1] == ["exec"]:
    query = sys.stdin.read()
    with open(state_path) as fh:
        st = json.load(fh)
    if "CREATE" in query:
        st["everything"] = st.get("everything", 0) + 2
        with open(state_path, "w") as fh:
            json.dump(st, fh)
        print("n")
        print(2)
    elif "written_by" in query:
        print("n")
        print(st.get("marked", 0))
    elif "STARTS WITH" in query:
        print("n")
        print(0 if os.environ.get("FAKE_BLIND") == "1" else st.get("everything", 0))
    else:
        sys.exit(3)
    sys.exit(0)
sys.exit(2)
'''


def _smoke_function(name: str) -> str:
    """One function of e2e-smoke.sh, as written there — the leg runs on the real helper."""
    match = re.search(rf"^{name}\(\) \{{.*?^\}}", SMOKE.read_text(), re.MULTILINE | re.DOTALL)
    assert match, f"{name} is not defined in {SMOKE}"
    return match.group(0)


def _run(
    tmp_path: Path, mode: str = "healthy", *, docker: bool = True, blind: bool = False,
    switch: str | None = None,
) -> str:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"everything": 0, "marked": 0}))
    server_py = tmp_path / "api.py"
    server_py.write_text(_API)
    port = free_port()
    server = subprocess.Popen(  # noqa: S603 — fixed argv
        [shutil.which("python3") or "python3", str(server_py), str(port), str(state), mode, PID],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert server.stdout is not None
        assert server.stdout.readline().strip() == "listening"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for tool in ("python3", "curl", "date", "sleep"):
            found = shutil.which(tool)
            assert found, f"the leg needs {tool}"
            (bin_dir / tool).symlink_to(found)
        if docker:
            fake = bin_dir / "docker"
            fake.write_text(_DOCKER)
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SMOKE_", "FAKE_"))}
        # The stand-in directory ALONE: a real docker on this host must not answer the no-docker case.
        env["PATH"] = str(bin_dir)
        env["FAKE_STATE"] = str(state)
        env["FAKE_NEO4J_CID"] = "neo4jcid"
        if blind:
            env["FAKE_BLIND"] = "1"
        if switch is not None:
            env["SMOKE_PROJECT_PURGE_LEG"] = switch
        driver = tmp_path / "driver.sh"
        driver.write_text(textwrap.dedent("""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
            smoke_curl() {{ curl "$@"; }}
            BASE="http://127.0.0.1:{port}"
            SMOKE_REPO_PATH="/projects/.ai-council-smoke"
            SMOKE_ANALYSIS_TIMEOUT=10
            SMOKE_POLL_INTERVAL=0
            SMOKE_PURGE_TIMEOUT=2
            SMOKE_PURGE_POLL=0.1
        """).format(port=port) + _smoke_function("smoke_project_purge") + "\n"
            + _smoke_function("smoke_wait_purge") + "\n"
            + f"source {LEG}\nproject_purge_leg\n"
            + 'echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"\n')
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
            timeout=60, check=False, env=env,
        )
        return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"
    finally:
        server.terminate()
        server.wait(timeout=10)
        time.sleep(0)


def test_the_red_lines_are_the_markers() -> None:
    assert set(_RED) == set(MARKERS)
    for marker, red in _RED.items():
        assert red == f"FAIL  {marker}"


def test_the_leg_uses_the_smoke_s_own_helpers() -> None:
    """Both helpers exist in the smoke, so the driver above runs the code the live gate runs."""
    assert "smoke_wait_purge" in _smoke_function("smoke_wait_purge")
    assert "smoke_project_purge" in _smoke_function("smoke_project_purge")


class TestAPurgeThatKeepsItsPromises:
    def test_every_promise_passes(self, tmp_path: Path) -> None:
        out = _run(tmp_path)
        for marker in MARKERS:
            assert f"PASS  {marker}" in out, out
        assert "TOTALS pass=6 fail=0 warn=0" in out and "exit=0" in out, out

    def test_the_counts_are_printed_not_only_a_verdict(self, tmp_path: Path) -> None:
        out = _run(tmp_path)
        assert "12 marked nodes, 0 after" in out, out
        assert "the receipt: 12 removed, 1 authored kept" in out, out


class TestAPurgeThatBreaksOne:
    @pytest.mark.parametrize(
        ("mode", "marker", "words"),
        [
            ("clear-stopped", "project-purge[clear-finished]", "graph-service timed out"),
            ("no-receipt", "project-purge[clear-finished]", "no receipt"),
            ("marks-nothing", "project-purge[clear-took-the-analysis]", "marked no node"),
            ("clear-leaves-marked", "project-purge[clear-took-the-analysis]", "12 of 12 marked nodes"),
            ("clear-takes-knowledge", "project-purge[clear-kept-knowledge]", "HTTP 404"),
            ("delete-stuck", "project-purge[delete-finished]", "did not finish"),
            ("overlay-left", "project-purge[nothing-left]", "1 of"),
            ("no-archive", "project-purge[knowledge-archived]", "no archive"),
            ("archive-without-entry", "project-purge[knowledge-archived]", "does not carry"),
        ],
    )
    def test_it_fails_on_its_own_marker_and_says_why(
        self, tmp_path: Path, mode: str, marker: str, words: str,
    ) -> None:
        out = _run(tmp_path, mode)
        assert _RED[marker] in out, out
        red_line = next(line for line in out.splitlines() if _RED[marker] in line)
        assert words in red_line, red_line
        assert "exit=0" in out, out


class TestWhatTheLegCannotSee:
    def test_without_docker_the_graph_half_is_declared_unverified(self, tmp_path: Path) -> None:
        out = _run(tmp_path, docker=False)
        assert "no docker or no neo4j container" in out, out
        assert "PASS  project-purge[clear-took-the-analysis]" not in out, out
        assert "PASS  project-purge[nothing-left]" not in out, out
        # The API half still judges.
        assert "PASS  project-purge[delete-finished]" in out, out
        assert "fail=0" in out and "exit=0" in out, out

    def test_a_count_that_saw_nothing_before_proves_nothing_after(self, tmp_path: Path) -> None:
        out = _run(tmp_path, blind=True)
        assert "nothing-left] not verified: the read saw no node before the deletion" in out, out
        assert "PASS  project-purge[nothing-left]" not in out, out

    def test_switched_off_it_asks_nothing(self, tmp_path: Path) -> None:
        out = _run(tmp_path, switch="0")
        assert "SKIP  project-purge" in out, out
        assert "TOTALS pass=0 fail=0 warn=0" in out, out
