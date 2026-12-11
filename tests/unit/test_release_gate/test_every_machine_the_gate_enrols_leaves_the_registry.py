"""Every machine the e2e gate enrols leaves the Developer VMs registry: revoked, then purged.

2026-10-31 the stand's registry held 226 rows, 209 of them revoked machines of the gate's own legs
(`smoke-fake-vm` 97, `smoke-push-vm` 93, `smoke-offline-agent` 16, `smoke-offline-vm` 3) and seven
live ones from runs stopped before their cleanup (knowledge/note/422b125cfdb245cab0f4973e09471500).
Each leg removed its machine with one `DELETE /api/v1/vms/{id}`, which only REVOKES: the row stays
on the page until `?purge=true`, which the server takes only for a revoked row. And a run that never
reached its cleanup left the machine live. `scripts/internal/smoke-machines.sh` owns each machine the
way `smoke-projects.sh` owns each project, on the same exit trap.

Two halves, each derived rather than listed:

- every request in `scripts/internal/*.sh` that enrols a machine is followed, in the function that
  sends it, by `smoke_own_vm`, and no script removes a machine except through the helper;
- the helper itself, run by bash against a stand-in for the gateway: removing is a revoke and then a
  purge; a removal the gateway confirmed is not asked twice; whatever is still owned at exit is
  revoked and purged then; a refusal is named, never dropped.
"""

from __future__ import annotations

import re
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.free_port import free_port
from tests.unit.test_release_gate.test_every_project_the_gate_makes_is_owned_until_it_is_gone import (
    _statements,
    _unit_of,
    _units,
)

REPO = Path(__file__).resolve().parents[3]
INTERNAL = REPO / "scripts" / "internal"
HELPER = INTERNAL / "smoke-machines.sh"

# A request that ENROLS a machine: a POST whose path ends at `/api/v1/vms` — not a POST to something
# under a machine (`/vms/<id>/token`), not a listing.
_ENROLS = re.compile(r"\bPOST\b.*?/api/v1/vms(?![\w/$?{-])")
# A request that removes one by hand: a DELETE of `/api/v1/vms/<id>`.
_REMOVES = re.compile(r"\bDELETE\b.*?/api/v1/vms/")


@dataclass(frozen=True)
class Site:
    path: Path
    line: int
    unit: str
    text: str


def _sites(path: Path, pattern: re.Pattern[str]) -> list[Site]:
    text = path.read_text(encoding="utf-8")
    units = _units(text)
    return [
        Site(path, start, _unit_of(units, start)[0], statement.strip())
        for start, statement in _statements(text)
        if not statement.lstrip().startswith("#") and pattern.search(statement)
    ]


def _owns_in_its_unit(site: Site) -> bool:
    text = site.path.read_text(encoding="utf-8")
    _, first, last = _unit_of(_units(text), site.line)
    return any(re.match(r"\s*(if .*; then\s*)?smoke_own_vm\b", line)
               for line in text.splitlines()[first - 1:last])


def _scripts() -> list[Path]:
    return sorted(INTERNAL.glob("*.sh"))


class TestEveryEnrolmentIsOwned:
    def test_the_walk_finds_every_enrolment(self) -> None:
        sites = [s for path in _scripts() for s in _sites(path, _ENROLS)]
        found = {(s.path.name, s.unit) for s in sites}
        # Known answers, read by hand on 2026-12-01: the smoke's workspace leg and the push half of
        # leg 17i. The paid build's legs are walked by the paid gates.
        assert {
            ("e2e-smoke.sh", "workspace_answer_leg"),
            ("github-push-lib.sh", "_ga_push"),
        } <= found, sorted(found)
        assert len(sites) >= 2, sites

    def test_every_enrolment_owns_what_it_made(self) -> None:
        unowned = [
            f"{s.path.relative_to(REPO)}:{s.line} ({s.unit}): {s.text[:120]}"
            for path in _scripts() for s in _sites(path, _ENROLS) if not _owns_in_its_unit(s)
        ]
        assert not unowned, (
            "these requests enrol a machine and the function that sends them never calls "
            "smoke_own_vm, so a run that ends before its cleanup leaves the machine live on the "
            "stand's registry:\n  " + "\n  ".join(unowned)
        )

    def test_no_script_removes_a_machine_by_hand(self) -> None:
        """A hand-written DELETE revokes and stops there: the row stays on the page for good."""
        by_hand = [
            f"{s.path.relative_to(REPO)}:{s.line} ({s.unit}): {s.text[:120]}"
            for path in _scripts() if path != HELPER for s in _sites(path, _REMOVES)
        ]
        assert not by_hand, by_hand

    def test_no_machine_is_owned_or_retired_inside_a_subshell(self) -> None:
        """`x=$(smoke_retire_vm …)` forgets the machine in a child shell that is gone at once."""
        inside = [
            f"{path.relative_to(REPO)}:{number}"
            for path in _scripts()
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"\$\([^)]*smoke_(own|retire)_vm", line)
        ]
        assert not inside, inside

    def test_every_owner_has_the_helper_sourced(self) -> None:
        missing = []
        for path in _scripts():
            text = path.read_text(encoding="utf-8")
            if path == HELPER or "smoke_own_vm" not in text:
                continue
            source = re.search(r"^\s*source .*/smoke-machines\.sh\"\s*$", text, re.MULTILINE)
            first_use = re.search(r"^\s*(if .*; then\s*)?smoke_own_vm\b", text, re.MULTILINE)
            if source is None or (first_use is not None and first_use.start() < source.start()):
                missing.append(path.name)
        assert not missing, missing

    def test_the_walk_sees_the_shape_it_guards(self, tmp_path: Path) -> None:
        """Known answers on a script written for it."""
        script = tmp_path / "sample-leg.sh"
        script.write_text(
            "unowned_leg() {\n"
            '  out=$(smoke_curl -s -X POST -H "Content-Type: application/json" \\\n'
            '    "$BASE/api/v1/vms" -d "{}")\n'
            '  smoke_curl -s -o /dev/null -X DELETE "$BASE/api/v1/vms/$vm_id"\n'
            "}\n"
            "owned_leg() {\n"
            '  out=$(curl -s -X POST -H "$AUTH" "$BASE/api/v1/vms" -d "{}")\n'
            '  smoke_own_vm "$id" "$name"\n'
            "}\n"
            "neither_leg() {\n"
            '  out=$(smoke_curl -s -X POST "$BASE/api/v1/vms/$id/token" -d "{}")\n'
            '  out=$(smoke_curl -s "$BASE/api/v1/vms")\n'
            "}\n",
            encoding="utf-8",
        )
        assert [(s.unit, _owns_in_its_unit(s)) for s in _sites(script, _ENROLS)] == [
            ("unowned_leg", False), ("owned_leg", True),
        ]
        assert [s.unit for s in _sites(script, _REMOVES)] == ["unowned_leg"]


@dataclass
class _Gateway:
    """Answers DELETE /api/v1/vms/<id>[?purge=true] by (kind, id); 204 unless told otherwise."""

    answers: dict[tuple[str, str], int] = field(default_factory=dict)
    calls: list[tuple[str, str, str]] = field(default_factory=list)


@pytest.fixture
def gateway() -> Iterator[tuple[_Gateway, int]]:
    state = _Gateway()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — BaseHTTPRequestHandler's contract
            return

        def do_DELETE(self) -> None:  # noqa: N802 — the stdlib's name
            path, _, query = self.path.partition("?")
            vm_id = path.rsplit("/", 1)[-1]
            kind = "purge" if query == "purge=true" else "revoke"
            state.calls.append((kind, vm_id, self.headers.get("Authorization", "")))
            self.send_response(state.answers.get((kind, vm_id), 204))
            self.send_header("Content-Length", "0")
            self.end_headers()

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
smoke_curl() { curl -s -H "Authorization: Bearer operator" "$@"; }
source "$HELPER"
"""

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"


def _shell(script: str, port: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — our own shell running our own helper
        ["bash", "-c", _HARNESS + script],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=60,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HELPER": str(HELPER), "BASE": f"http://127.0.0.1:{port}"},
    )


class TestRetiringAMachine:
    def test_it_is_revoked_then_purged_and_then_forgotten(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(
            f'smoke_own_vm {ONE} "smoke-fake-vm"\nsmoke_retire_vm {ONE}\necho "code=$SMOKE_VM_RETIRED"\n'
            "smoke_owned_vms\n",
            port,
        )
        assert done.returncode == 0, done.stderr
        assert [(k, i) for k, i, _ in state.calls] == [("revoke", ONE), ("purge", ONE)]
        assert done.stdout == "code=204\n", "a retired machine is not owned any more"
        assert done.stderr == "", "the exit had nothing left to do"

    def test_a_leg_acting_as_its_own_user_retires_with_its_own_header(
        self, gateway: tuple[_Gateway, int],
    ) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_vm {ONE} "smoke-push-vm"\nsmoke_retire_vm {ONE} "Authorization: Bearer leg"\n', port)
        assert done.returncode == 0, done.stderr
        assert [(k, a) for k, _, a in state.calls] == [("revoke", "Bearer leg"), ("purge", "Bearer leg")]

    def test_a_refused_purge_keeps_it_owned_and_the_exit_asks_again(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        state.answers[("purge", ONE)] = 500
        done = _shell(
            f'smoke_own_vm {ONE} "smoke-fake-vm"\nsmoke_retire_vm {ONE}\necho "code=$SMOKE_VM_RETIRED"\n', port,
        )
        assert done.stdout == "code=500\n"
        assert [(k, i) for k, i, _ in state.calls] == [
            ("revoke", ONE), ("purge", ONE), ("revoke", ONE), ("purge", ONE),
        ], "the exit revokes again — a no-op on a revoked row — and asks for the purge once more"
        assert f"NOT RECLAIMED  machine smoke-fake-vm ({ONE}): removing it answered HTTP 500" in done.stderr

    def test_a_refused_revoke_does_not_ask_for_the_purge(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        state.answers[("revoke", ONE)] = 503
        done = _shell(f'smoke_own_vm {ONE} "a"\nsmoke_retire_vm {ONE}\necho "code=$SMOKE_VM_RETIRED"\n', port)
        assert done.stdout == "code=503\n"
        assert ("purge", ONE) not in [(k, i) for k, i, _ in state.calls], (
            "the server refuses a purge of a row that is not revoked; asking anyway hides the real refusal"
        )

    def test_a_machine_already_gone_is_forgotten_quietly(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        state.answers[("revoke", ONE)] = 404
        done = _shell(f'smoke_own_vm {ONE} "a"\nsmoke_retire_vm {ONE}\necho "code=$SMOKE_VM_RETIRED"\n', port)
        assert done.stdout == "code=404\n"
        assert [(k, i) for k, i, _ in state.calls] == [("revoke", ONE)]
        assert done.stderr == ""


class TestWhatIsOwnedLeavesTheRegistryWhenTheShellEnds:
    def test_an_ordinary_exit_revokes_and_purges_it(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_vm {ONE} "smoke-fake-vm"\necho reached\n', port)
        assert done.returncode == 0, done.stderr
        assert [(k, i, a) for k, i, a in state.calls] == [
            ("revoke", ONE, "Bearer operator"), ("purge", ONE, "Bearer operator"),
        ]
        assert f"RECLAIMED  machine smoke-fake-vm ({ONE})" in done.stderr
        assert done.stdout == "reached\n", "the reclaim writes to stderr, never into the run's own output"

    def test_a_failure_under_set_e_reclaims_it_and_keeps_the_failure(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = _shell(f'smoke_own_vm {ONE} "smoke-offline-agent"\nfalse\necho never\n', port)
        assert done.returncode == 1
        assert "never" not in done.stdout
        assert [(k, i) for k, i, _ in state.calls] == [("revoke", ONE), ("purge", ONE)]

    def test_projects_and_machines_share_one_exit(self, gateway: tuple[_Gateway, int]) -> None:
        """The machine's helper arms the trap the project's helper owns: one exit, both reclaimed, and a
        caller's own EXIT trap still runs after them."""
        state, port = gateway
        done = _shell(
            "trap 'echo CALLER-TRAP' EXIT\n"
            f'smoke_own_vm {ONE} "vm-a"\nsmoke_own_vm {TWO} "vm-b"\nsmoke_retire_vm {ONE}\n'
            'source "$HELPER"\n',
            port,
        )
        assert done.returncode == 0, done.stderr
        assert [(k, i) for k, i, _ in state.calls] == [
            ("revoke", ONE), ("purge", ONE), ("revoke", TWO), ("purge", TWO),
        ], "a second source keeps what the first recorded, and a retired machine is not asked twice"
        assert done.stdout == "CALLER-TRAP\n"

    def test_a_shell_without_smoke_curl_names_what_to_remove_by_hand(self, gateway: tuple[_Gateway, int]) -> None:
        state, port = gateway
        done = subprocess.run(  # noqa: S603 — our own shell
            ["bash", "-c", f'set -euo pipefail\nsource "$HELPER"\nsmoke_own_vm {ONE} "a"\n'],  # noqa: S607
            capture_output=True, text=True, check=False, timeout=60,
            env={"PATH": "/usr/bin:/bin", "HELPER": str(HELPER), "BASE": f"http://127.0.0.1:{port}"},
        )
        assert state.calls == []
        assert f"NOT RECLAIMED  machine a ({ONE}): smoke_curl is not defined" in done.stderr

    def test_a_stand_that_does_not_answer_is_named(self) -> None:
        done = _shell(f'smoke_own_vm {ONE} "a"\n', free_port())
        assert f"NOT RECLAIMED  machine a ({ONE}): removing it answered HTTP 000" in done.stderr
