"""Smoke leg 17c must go red when an analysis checks out a tag named like its branch (ADR-131).

The REAL leg (``scripts/internal/branch-analysis-leg.sh``) is ``source``-d under the smoke's
``set -euo pipefail`` and driven against a stub of the product's API. Only the product is
stubbed; the road the leg builds is real: a real bare repository, the real scripted GitHub
(``fake_github.py --public-git-root``) serving it as a public repository over smart HTTP, and a
stub "analysis" that clones anonymously and
fetches THROUGH that forge with a real git — the way the orchestrator does — and records the head
it checked out as ``repo_heads``, and the classes of that tree as the graph.

## The stub analyses three ways

    branch       the fixed checkout: fetch the explicit ref, check out its commit   -> all PASS
    tag          the old checkout: ``fetch origin main``, check out FETCH_HEAD       -> both RED
    fresh-clone  re-clones every time, so the fetch road never runs                  -> NO pass

The third is the leg's positive control seen from the other side: a second analysis that
re-clones takes the branch on the OLD code too, so a leg that passed there would be passing on a
road it never saw taken. The orchestrator's own log line for the fetch path is what the leg reads
to know, and the last test pins that the line it looks for is the one the orchestrator writes.
"""
from __future__ import annotations

import json
import os
import re
import socket
import stat
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "branch-analysis-leg.sh"
CLONE_REPO = REPO / "services" / "orchestrator" / "src" / "orchestrator_service" / "activities" / "clone_repo.py"

OPERATOR = "operator-token"
LEG_TOKEN = "leg-token"

_STUB_API = r'''
import json, os, shutil, subprocess, sys, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MODE = os.environ["STUB_TAKES"]
CLONES = os.environ["STUB_CLONES"]
ORCH_LOG = os.environ["STUB_ORCH_LOG"]
CALLS = os.environ["STUB_CALLS"]
STATE = {"projects": {}, "jobs": {}, "graph": {}}
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0"}


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True,
                          check=True).stdout.strip()


def analyse(pid):
    if MODE == "fails":
        return {"status": "FAILED", "error_message": "Clone failed: scripted", "repo_heads": None}
    url = STATE["projects"][pid]["canonical_url"].replace("host.docker.internal", "127.0.0.1")
    repo = os.path.join(CLONES, pid, "repo")
    if not os.path.isdir(repo) or MODE == "fresh-clone":
        shutil.rmtree(repo, ignore_errors=True)
        git("clone", "-q", "--depth=5", "--branch=main", url, repo)
    else:
        with open(ORCH_LOG, "a") as log:
            log.write(f"INFO clone_or_pull_repo: fetching branch=main (depth=5) in /clones/{pid}/repo\n")
        if MODE == "tag":
            git("fetch", "-q", "--depth=5", "origin", "main", cwd=repo)
            git("checkout", "-q", "-f", "-B", "main", "FETCH_HEAD", cwd=repo)
        else:
            git("fetch", "-q", "--depth=5", "origin", "+refs/heads/main:refs/remotes/origin/main", cwd=repo)
            git("checkout", "-q", "-f", "-B", "main", "refs/remotes/origin/main", cwd=repo)
    classes = set()
    for name in os.listdir(repo):
        if name.endswith(".py"):
            for line in open(os.path.join(repo, name)):
                if line.startswith("class "):
                    classes.add(line.split()[1].split(":")[0].split("(")[0])
    STATE["graph"][pid] = sorted(classes)
    return {"status": "COMPLETED", "error_message": None,
            "repo_heads": {"repo": git("rev-parse", "HEAD", cwd=repo)}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self, code, payload=None):
        body = json.dumps(payload if payload is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, body):
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ") or "-"
        with open(CALLS, "a") as fh:
            fh.write(json.dumps({"method": self.command, "path": urlparse(self.path).path,
                                 "token": token, "body": body}) + "\n")

    def _body(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return json.loads(raw) if raw else {}

    def do_POST(self):
        body = self._body()
        self._record(body)
        path = urlparse(self.path).path
        if path == "/api/v1/admin/users":
            return self._answer(201, {"id": "leg-user", "email": body.get("email")})
        if path == "/api/v1/auth/login":
            return self._answer(200, {"access_token": "LEG_TOKEN"})
        if path == "/api/v1/projects":
            pid = str(uuid.uuid4())
            STATE["projects"][pid] = body
            return self._answer(201, {"id": pid, "name": body.get("name")})
        if path == "/api/v1/analysis":
            job = str(uuid.uuid4())
            STATE["jobs"][job] = {"job_id": job, **analyse(body["project_id"])}
            return self._answer(200, {"job_id": job, "status": "PENDING"})
        return self._answer(404, {"detail": "unscripted"})

    def do_GET(self):
        self._record(None)
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if parts[:3] == ["api", "v1", "analysis"] and len(parts) == 4:
            return self._answer(200, STATE["jobs"][parts[3]])
        if parts[:3] == ["api", "v1", "projects"] and len(parts) == 5 and parts[4] == "search":
            query = (parse_qs(url.query).get("q") or [""])[0]
            names = [n for n in STATE["graph"].get(parts[3], []) if query in n]
            return self._answer(200, {"results": [
                {"fqn": f"{parts[3]}::python_class/{n}", "name": n} for n in names
            ], "total": len(names), "query": query})
        return self._answer(404, {"detail": "unscripted"})

    def do_DELETE(self):
        # ADR-180: the product answers a deletion 202 — started, not done.
        self._record(self._body())
        return self._answer(202, {"kind": "delete", "workflow_id": "project-purge-delete-leg", "started": True})

    def do_PATCH(self):
        self._record(self._body())
        return self._answer(200, {"id": "leg-user", "is_active": False})


server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler)
print("listening", flush=True)
server.serve_forever()
'''.replace("LEG_TOKEN", LEG_TOKEN)

_STUB_DOCKER = """\
#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[:1] == ["ps"]:
    print(os.environ.get("STUB_ORCH_CID", ""))
elif args[:1] == ["exec"]:
    if os.environ.get("STUB_RESOLVES") != "1":
        sys.exit(2)
    print("172.30.0.1       host.docker.internal")
elif args[:1] == ["logs"]:
    path = os.environ["STUB_ORCH_LOG"]
    if os.path.exists(path):
        sys.stderr.write(open(path).read())
else:
    sys.exit(2)
"""


class _World:
    def __init__(self, root: Path, takes: str) -> None:
        self.root = root
        self.calls = root / "calls.jsonl"
        self.orch_log = root / "orchestrator.log"
        self.clones = root / "clones"
        self.clones.mkdir()
        self.api_port = free_port()
        self.forge_port = free_port()
        (root / "stub_api.py").write_text(_STUB_API)
        self.env = {
            **os.environ,
            "STUB_TAKES": takes,
            "STUB_CLONES": str(self.clones),
            "STUB_ORCH_LOG": str(self.orch_log),
            "STUB_CALLS": str(self.calls),
            "STUB_ORCH_CID": "orch123",
            "STUB_RESOLVES": "1",
        }
        self.api = subprocess.Popen(  # noqa: S603 — fixed argv
            [sys.executable, str(root / "stub_api.py"), str(self.api_port)],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        assert self.api.stdout is not None
        assert self.api.stdout.readline().strip() == "listening"
        bin_dir = root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(_STUB_DOCKER)
        docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"

    def run(self, **overrides: str) -> str:
        driver = self.root / "driver.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""
            SCRIPT_DIR={REPO / "scripts" / "internal"}
            BASE=http://127.0.0.1:{self.api_port}
            AUTH="Authorization: Bearer {OPERATOR}"
            SMOKE_ANALYSIS_TIMEOUT=60
            SMOKE_POLL_INTERVAL=0
            BRANCH_ANALYSIS_FORGE_PORT={self.forge_port}
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
            smoke_curl() {{ curl -H "$AUTH" "$@"; }}
            source {LEG}
            branch_analysis_leg
            echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
        """))
        env = {**self.env, **overrides}
        proc = subprocess.run(  # noqa: S603 — fixed argv
            ["/bin/bash", str(driver)], capture_output=True, text=True, timeout=180,
            check=False, env=env,
        )
        return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"

    def recorded(self) -> list[dict[str, Any]]:
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def close(self) -> None:
        self.api.terminate()
        self.api.wait(timeout=10)


@pytest.fixture
def world(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[_World]:
    stub = _World(tmp_path, getattr(request, "param", "branch"))
    try:
        yield stub
    finally:
        stub.close()


def _forge_is_down(port: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.1)
    return False


@pytest.mark.parametrize("world", ["branch"], indirect=True)
def test_the_fixed_checkout_passes_and_the_leg_cleans_up(world: _World) -> None:
    out = world.run()
    for marker in ("clone-took-the-branch", "took-the-branch", "not-the-tag"):
        assert f"PASS  branch-analysis[{marker}]" in out, out
    assert "TOTALS pass=3 fail=0 warn=0" in out and "exit=0" in out, out

    calls = world.recorded()
    created = next(c for c in calls if c["method"] == "POST" and c["path"] == "/api/v1/projects")
    # A GitHub project (OC-4.2): the open build's forge, its repository's GitHub slug, and the
    # address of the scripted GitHub that served the clone above.
    slug = created["body"]["provider_project_id"]
    assert created["body"]["provider"] == "github", created["body"]
    assert re.fullmatch(r"smoke/branch-analysis-[0-9a-f]{12}", slug), slug
    assert created["body"]["canonical_url"] == f"http://host.docker.internal:{world.forge_port}/{slug}.git"
    deleted = [c for c in calls if c["method"] == "DELETE"]
    assert deleted and deleted[0]["body"] == {"confirm_name": created["body"]["name"]}, deleted
    retired = [c for c in calls if c["method"] == "PATCH"]
    assert retired and retired[0]["body"] == {"is_active": False}, retired
    # The operator is used for exactly two admin-only calls: minting the leg's user and retiring it.
    as_operator = sorted(f"{c['method']} {c['path']}" for c in calls if c["token"] == OPERATOR)
    assert as_operator == ["PATCH /api/v1/admin/users/leg-user", "POST /api/v1/admin/users"], as_operator
    assert _forge_is_down(world.forge_port), "the leg left its scripted forge running"


@pytest.mark.parametrize("world", ["tag"], indirect=True)
def test_the_old_checkout_reddens_both_markers(world: _World) -> None:
    out = world.run()
    assert "PASS  branch-analysis[clone-took-the-branch]" in out, out
    assert "FAIL  branch-analysis[took-the-branch]" in out, out
    assert "FAIL  branch-analysis[not-the-tag]" in out, out
    assert "the tag" in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize("world", ["fresh-clone"], indirect=True)
def test_a_second_analysis_that_re_cloned_is_not_a_pass(world: _World) -> None:
    out = world.run()
    assert "PASS  branch-analysis[took-the-branch]" not in out, out
    assert "PASS  branch-analysis[not-the-tag]" not in out, out
    assert "fetch" in out and "NOT verified" in out, out
    assert "fail=0" in out, out


@pytest.mark.parametrize("world", ["fails"], indirect=True)
def test_a_first_analysis_that_fails_is_named_and_the_rest_declared_unchecked(world: _World) -> None:
    out = world.run()
    assert "FAIL  branch-analysis[clone-took-the-branch]" in out, out
    assert "Clone failed: scripted" in out, out
    assert "PASS  branch-analysis[took-the-branch]" not in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize("world", ["branch"], indirect=True)
def test_an_orchestrator_that_cannot_reach_the_host_is_a_declared_skip(world: _World) -> None:
    out = world.run(STUB_RESOLVES="0")
    assert "WARN" in out and "host.docker.internal" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert world.recorded() == [], "a skip must be decided before anything is created"


@pytest.mark.parametrize("world", ["branch"], indirect=True)
def test_the_switch_is_a_declared_skip(world: _World) -> None:
    """A SKIP, not a WARN: the whole-smoke fixture switches this leg off, and its degradation
    scenarios assert an exact warning count."""
    out = world.run(SMOKE_BRANCH_ANALYSIS_LEG="0")
    assert "SKIP  branch-analysis leg (SMOKE_BRANCH_ANALYSIS_LEG=0)" in out, out
    assert "NOT verified" in out, out
    assert "TOTALS pass=0 fail=0 warn=0" in out, out
    assert world.recorded() == []


def test_the_fetch_line_the_leg_reads_is_the_one_the_orchestrator_writes() -> None:
    """Derived from the producer: the leg's evidence that the FETCH road ran is a log line, and a
    reworded line would turn every run into "not verified" without anyone noticing why."""
    leg = LEG.read_text(encoding="utf-8")
    wanted = re.search(r'^_BA_FETCH_LINE="([^"]+)"', leg, re.MULTILINE)
    assert wanted, "the leg must name the orchestrator line it reads"
    produced = re.findall(r'"(clone_or_pull_repo: fetching branch=)%s', CLONE_REPO.read_text(encoding="utf-8"))
    assert produced, "clone_repo.py no longer logs the fetch path the leg reads"
    assert wanted.group(1) == produced[0] + "main", (wanted.group(1), produced)
