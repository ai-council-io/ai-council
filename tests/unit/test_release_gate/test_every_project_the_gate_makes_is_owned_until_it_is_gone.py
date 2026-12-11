"""Every project the e2e gate makes is owned by the shell that made it until its deletion is confirmed.

2026-10-25 the stand held 14 projects no run had deleted: 11 `smoke-review-lines-*` built by hand
drivers that ran 16h and 16zg with the gate's own helpers and never reached section 17 — the only
place that deleted them — and a `smoke-test` pair from a gate stopped early. Each was analysed again
every night. `scripts/internal/smoke-projects.sh` makes the shell that created a project its owner:
whatever is still owned when the shell exits is deleted then, however the run ended.

Two halves, each derived rather than listed:

- every request in `scripts/internal/*.sh` that creates a project is followed, in the function that
  sends it, by `smoke_own_project` — the population is read off the scripts, with a floor so a walk
  that finds nothing cannot pass;
- the helper itself, run by bash against a stand-in for the gateway: an ordinary exit, a failure
  under `set -e` and SIGTERM each delete what is owned; a confirmed deletion is not asked twice.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

from tests.free_port import free_port
from tests.waiting import wait_until_blocking

REPO = Path(__file__).resolve().parents[3]
INTERNAL = REPO / "scripts" / "internal"
HELPER = INTERNAL / "smoke-projects.sh"
SMOKE = INTERNAL / "e2e-smoke.sh"

# A request that CREATES a project: a POST whose path ends at `/api/v1/projects` — not a POST to
# something under a project (`/projects/<id>/analysis`), not a listing.
_CREATES = re.compile(r"\bPOST\b.*?/api/v1/projects(?![\w/$?{-])")
_FUNCTION_START = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{")
_SECTION = re.compile(r'^echo "--- ')


@dataclass(frozen=True)
class Site:
    path: Path
    line: int
    unit: str
    text: str


def _statements(text: str) -> list[tuple[int, str]]:
    """Lines joined across trailing backslashes, each with the number of its first line."""
    joined: list[tuple[int, str]] = []
    buf, start = "", 0
    for number, line in enumerate(text.splitlines(), 1):
        if not buf:
            start = number
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        joined.append((start, buf + line))
        buf = ""
    return joined


def _units(text: str) -> list[tuple[str, int, int]]:
    """Top-level functions (`name() {` to the `}` in column one) and, outside them, smoke sections."""
    lines = text.splitlines()
    units: list[tuple[str, int, int]] = []
    current: tuple[str, int] | None = None
    for number, line in enumerate(lines, 1):
        if current is None and (m := _FUNCTION_START.match(line)):
            current = (m.group(1), number)
        elif current is not None and line.startswith("}"):
            units.append((current[0], current[1], number))
            current = None
    section_start, section_name = 1, "top of file"
    for number, line in enumerate([*lines, 'echo "--- end'], 1):
        if _SECTION.match(line):
            units.append((section_name, section_start, number - 1))
            section_start, section_name = number, line.split('"')[1][:40]
    return units


def _unit_of(units: list[tuple[str, int, int]], line: int) -> tuple[str, int, int]:
    """The narrowest unit holding the line: a function inside a section wins over the section."""
    holding = [u for u in units if u[1] <= line <= u[2]]
    return min(holding, key=lambda u: u[2] - u[1])


def creation_sites(path: Path) -> list[Site]:
    text = path.read_text(encoding="utf-8")
    units = _units(text)
    sites = []
    for start, statement in _statements(text):
        if statement.lstrip().startswith("#") or not _CREATES.search(statement):
            continue
        name, _, _ = _unit_of(units, start)
        sites.append(Site(path, start, name, statement.strip()))
    return sites


def owns_in_its_unit(site: Site) -> bool:
    text = site.path.read_text(encoding="utf-8")
    _, first, last = _unit_of(_units(text), site.line)
    body = text.splitlines()[first - 1:last]
    return any(re.match(r"\s*(if .*; then\s*)?smoke_own_project\b", line) for line in body)


def _scripts() -> list[Path]:
    return sorted(INTERNAL.glob("*.sh"))


class TestEveryCreationIsOwned:
    def test_the_walk_finds_every_creation(self) -> None:
        sites = [s for path in _scripts() for s in creation_sites(path)]
        found = {(s.path.name, s.unit) for s in sites}
        # Known answers, read by hand on 2026-11-25: the smoke's pair, its workspace leg, the lines
        # project, and the legs that make projects of their own.
        assert {
            ("e2e-smoke.sh", "--- 11. Projects: create ---"),
            ("e2e-smoke.sh", "workspace_answer_leg"),
            ("review-lines-leg.sh", "review_lines_leg"),
            ("project-purge-leg.sh", "project_purge_leg"),
            ("branch-analysis-leg.sh", "branch_analysis_leg"),
            ("github-app-leg.sh", "github_app_leg"),
            ("github-app-leg.sh", "_ga_by_link"),
            ("tracker-leg-lib.sh", "_tl_project"),
        } <= found, sorted(found)
        assert len(sites) >= 9, sites

    def test_every_creation_owns_what_it_made(self) -> None:
        unowned = [
            f"{s.path.relative_to(REPO)}:{s.line} ({s.unit}): {s.text[:120]}"
            for path in _scripts() for s in creation_sites(path) if not owns_in_its_unit(s)
        ]
        assert not unowned, (
            "these requests create a project and the function that sends them never calls "
            "smoke_own_project, so a run that ends before its cleanup leaves the project on the "
            "stand — and every night it is analysed again:\n  " + "\n  ".join(unowned)
        )

    def test_no_project_is_owned_inside_a_subshell(self) -> None:
        """`x=$(smoke_own_project …)` records the project in a child shell that is gone at once."""
        inside = [
            f"{path.relative_to(REPO)}:{number}"
            for path in _scripts()
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"\$\([^)]*smoke_own_project", line)
        ]
        assert not inside, inside

    def test_every_owner_has_the_helper_sourced(self) -> None:
        """A driver sourcing a leg gets the helper with it, so the leg sources it itself."""
        missing = []
        for path in _scripts():
            text = path.read_text(encoding="utf-8")
            if path == HELPER or "smoke_own_project" not in text:
                continue
            source = re.search(r"^\s*source .*/smoke-projects\.sh\"\s*$", text, re.MULTILINE)
            first_use = re.search(r"^\s*(if .*; then\s*)?smoke_own_project\b", text, re.MULTILINE)
            if source is None or (first_use is not None and first_use.start() < source.start()):
                missing.append(path.name)
        assert not missing, missing

    def test_the_walk_sees_the_shape_it_guards(self, tmp_path: Path) -> None:
        """Known answers on a script written for it: one unowned creation, one owned, two non-creations."""
        script = tmp_path / "sample-leg.sh"
        script.write_text(
            "unowned_leg() {\n"
            '  out=$(smoke_curl -s -X POST -H "Content-Type: application/json" \\\n'
            '    "$BASE/api/v1/projects" -d "{}")\n'
            "}\n"
            "owned_leg() {\n"
            '  out=$(_x_api POST /api/v1/projects "{}")\n'
            '  smoke_own_project "$id" "$name"\n'
            "}\n"
            "neither_leg() {\n"
            '  out=$(_x_api POST "/api/v1/projects/$id/analysis" "{}")\n'
            '  out=$(smoke_curl -s "$BASE/api/v1/projects")\n'
            "}\n",
            encoding="utf-8",
        )
        sites = creation_sites(script)
        assert [(s.unit, owns_in_its_unit(s)) for s in sites] == [("unowned_leg", False), ("owned_leg", True)]


class TestSectionSeventeenDeletesWhatIsOwned:
    def test_the_cleanup_walks_the_owned_projects_not_a_list_of_its_own(self) -> None:
        text = SMOKE.read_text(encoding="utf-8")
        section = text[text.index('echo "--- 17. Cleanup'):text.index('echo "--- 17b.')]
        assert "smoke_owned_projects" in section, "section 17 must delete what this run owns"
        assert not re.search(r'^cleanup_project "\$\{', section, re.MULTILINE), (
            "a hand-written cleanup call is a second list beside the one the creations write"
        )

    def test_the_cleanup_tells_the_owner_what_its_delete_answered(self) -> None:
        text = SMOKE.read_text(encoding="utf-8")
        body = text[text.index("cleanup_project() {"):text.index('echo "--- 17b.')]
        assert "smoke_project_deleted" in body


@dataclass
class _Gateway:
    answer: int = 202
    deletes: list[tuple[str, dict]] = field(default_factory=list)


@pytest.fixture
def gateway() -> Iterator[tuple[_Gateway, int]]:
    state = _Gateway()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — BaseHTTPRequestHandler's contract
            return

        def do_DELETE(self) -> None:  # noqa: N802 — the stdlib's name
            length = int(self.headers.get("Content-Length") or 0)
            state.deletes.append((unquote(urlparse(self.path).path), json.loads(self.rfile.read(length) or b"{}")))
            raw = json.dumps({"kind": "delete", "started": True}).encode()
            self.send_response(state.answer)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield state, port
    finally:
        server.shutdown()
        server.server_close()


_HARNESS = r"""
set -euo pipefail
smoke_curl() { curl -s -H "$AUTH" "$@"; }
AUTH="Authorization: Bearer t"
source "$HELPER"
"""

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"


def _children_named(pid: int, name: str) -> bool:
    try:
        children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        return any(Path(f"/proc/{child}/comm").read_text().strip() == name for child in children)
    except FileNotFoundError:
        return False


def _shell(script: str, port: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — our own shell running our own helper
        ["bash", "-c", _HARNESS + script],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=60,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HELPER": str(HELPER), "BASE": f"http://127.0.0.1:{port}"},
    )


class TestWhatIsOwnedIsDeletedWhenTheShellEnds:
    def test_an_ordinary_exit_deletes_it_by_its_name(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_project {ONE} "smoke-review-lines-7"\necho reached\n', port)
        assert done.returncode == 0, done.stderr
        assert state.deletes == [(f"/api/v1/projects/{ONE}", {"confirm_name": "smoke-review-lines-7"})]
        assert f"RECLAIMED  project smoke-review-lines-7 ({ONE})" in done.stderr
        assert done.stdout == "reached\n", "the reclaim writes to stderr, never into the run's own output"

    def test_a_failure_under_set_e_deletes_it_and_keeps_the_failure(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_project {ONE} "smoke-test"\nfalse\necho never\n', port)
        assert done.returncode == 1
        assert "never" not in done.stdout
        assert [path for path, _ in state.deletes] == [f"/api/v1/projects/{ONE}"]

    @pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["ctrl-c", "sigterm"])
    def test_a_stopped_run_deletes_it(self, gateway: tuple[_Gateway, int], sig: signal.Signals) -> None:
        """Signalled as a terminal signals it: the whole group, the shell and the child it waits on.

        Sent once the child exists. A signal that lands while the shell is still starting it reaches
        the shell alone, and bash acts on it when that child ends (5.2.21: a 30 s sleep held it 30 s,
        reproduced by signalling straight after `owned`) — said in the helper, not exercised here.
        """
        state, port = gateway
        proc = subprocess.Popen(  # noqa: S603 — our own shell
            ["bash", "-c", _HARNESS + f'smoke_own_project {ONE} "smoke-test"\necho owned\nsleep 30\n'],  # noqa: S607
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HELPER": str(HELPER), "BASE": f"http://127.0.0.1:{port}"},
        )
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline() == "owned\n"
            # The child must BE sleep: a forked shell that has not exec'd yet holds bash's handlers,
            # takes the signal, and the sleep it becomes never hears of it.
            wait_until_blocking(lambda: _children_named(proc.pid, "sleep"), what="the shell's `sleep` to start")
            os.killpg(proc.pid, sig)
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        wait_until_blocking(lambda: bool(state.deletes), what="the DELETE a stopped shell sends on its way out")
        assert [path for path, _ in state.deletes] == [f"/api/v1/projects/{ONE}"]
        assert proc.returncode == -sig

    def test_a_confirmed_deletion_is_not_asked_twice(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(
            f'smoke_own_project {ONE} "a"\nsmoke_own_project {TWO} "b"\n'
            f"smoke_project_deleted {ONE} 202\n",
            port,
        )
        assert done.returncode == 0, done.stderr
        assert [path for path, _ in state.deletes] == [f"/api/v1/projects/{TWO}"]

    def test_a_refused_deletion_is_asked_again_on_the_way_out(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_project {ONE} "a"\nsmoke_project_deleted {ONE} 503\n', port)
        assert done.returncode == 0, done.stderr
        assert [path for path, _ in state.deletes] == [f"/api/v1/projects/{ONE}"]

    def test_a_project_already_gone_is_quiet(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        state.answer = 404
        done = _shell(f'smoke_own_project {ONE} "a"\n', port)
        assert done.returncode == 0
        assert len(state.deletes) == 1 and done.stderr == ""

    def test_a_deletion_that_fails_names_what_to_remove_by_hand(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        state.answer = 500
        done = _shell(f'smoke_own_project {ONE} "smoke-workspace"\n', port)
        assert done.returncode == 0
        assert f"NOT RECLAIMED  project smoke-workspace ({ONE}): DELETE answered HTTP 500" in done.stderr

    def test_a_stand_that_does_not_answer_is_named_too(self) -> None:
        done = _shell(f'smoke_own_project {ONE} "a"\n', free_port())
        assert f"NOT RECLAIMED  project a ({ONE}): DELETE answered HTTP 000" in done.stderr

    def test_the_caller_s_own_exit_trap_still_runs(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f"trap 'echo CALLER-TRAP' EXIT\nsmoke_own_project {ONE} \"a\"\n", port)
        assert done.returncode == 0, done.stderr
        assert done.stdout == "CALLER-TRAP\n"
        assert len(state.deletes) == 1

    def test_a_second_source_keeps_what_the_first_recorded(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_project {ONE} "a"\nsource "$HELPER"\nsmoke_owned_projects\n', port)
        assert done.stdout == f"{ONE}\ta\n"
        assert len(state.deletes) == 1

    def test_nothing_owned_sends_nothing(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        start = time.monotonic()
        done = _shell("echo reached\n", port)
        assert done.returncode == 0 and state.deletes == []
        assert time.monotonic() - start < 30
