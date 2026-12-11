"""The stand-in helpers a smoke leg runs in a container do what a real host does in their place.

A leg that installs the agent into a container cannot run systemd there, nor publish the stand's
ports into its own network, so two small helpers (scripts/internal/vm-stand-in) stand in for them —
and a stand-in that differs from the real thing is exactly how a property passes its test and
ships broken:

* `run_unit.py` starts a service from its INSTALLED unit file the way systemd does: as the unit's
  User and Group with that user's supplementary groups, in its WorkingDirectory, with its
  EnvironmentFile read before privileges drop and its own Environment lines on top.
* `tcp_forward.py` carries a TCP connection both ways, whole, to a target — what a host's
  published ports are on a real install.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
HELPERS = REPO / "scripts" / "internal" / "vm-stand-in"


def _plan(unit: Path) -> dict[str, object]:
    out = subprocess.run([sys.executable, str(HELPERS / "run_unit.py"), "--print", str(unit)],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


# --- run_unit.py --------------------------------------------------------------------------------


def test_the_unit_a_vm_installer_writes_is_started_as_systemd_would(tmp_path: Path) -> None:
    """A developer VM runs the unit install-council-agent.sh writes: the boot guard first, as root
    ("+"), then the agent from the runtime's venv with the runtime's tools on PATH."""
    installer = (REPO / "infrastructure" / "scripts" / "install-council-agent.sh").read_text(encoding="utf-8")
    opening = "cat > \"${unit_file}\" <<'EOF'\n"
    start = installer.index(opening) + len(opening)
    unit = tmp_path / "council-agent.service"
    unit.write_text(installer[start:installer.index("\nEOF\n", start)])

    plan = _plan(unit)

    assert plan["pre"] == [["/usr/local/sbin/council-agent-boot-guard.sh"]]
    assert plan["user"] == "council-agent"
    assert plan["argv"] == ["/opt/ai-council/venv/bin/council-agent"]
    env = plan["environment"]
    assert isinstance(env, dict)
    assert str(env["PATH"]).startswith("/opt/ai-council/bin:")


def test_a_failing_pre_command_stops_the_start(tmp_path: Path) -> None:
    """systemd does not start a service whose ExecStartPre failed; neither does the runner."""
    unit = tmp_path / "svc.service"
    unit.write_text("[Service]\nExecStartPre=+/bin/false\nExecStart=/bin/echo started\n")

    result = subprocess.run([sys.executable, str(HELPERS / "run_unit.py"), str(unit)],
                            capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode != 0
    assert "started" not in result.stdout
    assert "ExecStartPre=+/bin/false failed" in result.stderr


def test_a_command_given_after_the_unit_runs_with_the_units_environment(tmp_path: Path) -> None:
    """How the leg asks `codex --version` of the agent's own PATH and identity."""
    unit = tmp_path / "svc.service"
    unit.write_text("[Service]\nEnvironment=PROBE=from-unit\nExecStart=/bin/false\n")

    result = subprocess.run(
        [sys.executable, str(HELPERS / "run_unit.py"), str(unit), "--", "sh", "-c", 'echo "$PROBE"'],
        capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "from-unit"


def test_a_unit_line_the_runner_does_not_know_is_refused_by_name(tmp_path: Path) -> None:
    """A directive that changes how the process starts must not be ignored silently."""
    unit = tmp_path / "x.service"
    unit.write_text("[Service]\nUser=nobody\nExecStart=/bin/true\nAmbientCapabilities=CAP_NET_ADMIN\n")

    result = subprocess.run([sys.executable, str(HELPERS / "run_unit.py"), "--print", str(unit)],
                            capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode != 0
    assert "AmbientCapabilities" in result.stderr


def test_environment_files_are_read_as_systemd_reads_them_and_unit_lines_win(tmp_path: Path) -> None:
    env_file = tmp_path / "svc.env"
    env_file.write_text("# comment\n; also a comment\n\nA=from-file\nQUOTED=\"two words\"\nB=keep=eq\n")
    unit = tmp_path / "svc.service"
    unit.write_text(
        "[Unit]\nDescription=x\n[Service]\nType=simple\n"
        f"EnvironmentFile={env_file}\nEnvironmentFile=-{tmp_path}/missing.env\n"
        "Environment=A=from-unit\nExecStart=/usr/bin/env\nRestart=on-failure\n")

    env = _plan(unit)["environment_after_files"]

    assert isinstance(env, dict)
    assert env["A"] == "from-unit"
    assert env["QUOTED"] == "two words"
    assert env["B"] == "keep=eq"


def test_a_required_environment_file_that_is_missing_stops_the_start(tmp_path: Path) -> None:
    unit = tmp_path / "svc.service"
    unit.write_text(f"[Service]\nEnvironmentFile={tmp_path}/absent.env\nExecStart=/usr/bin/env\n")

    result = subprocess.run([sys.executable, str(HELPERS / "run_unit.py"), str(unit)],
                            capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode != 0
    assert result.stdout == "", "the service started without its environment file"
    assert "absent.env" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="needs an unprivileged runner to see the drop refused")
def test_starting_a_unit_with_a_user_needs_the_privilege_to_become_it(tmp_path: Path) -> None:
    """The runner never quietly runs a service as whoever started it."""
    unit = tmp_path / "svc.service"
    unit.write_text("[Service]\nUser=nobody\nExecStart=/usr/bin/id -un\n")

    result = subprocess.run([sys.executable, str(HELPERS / "run_unit.py"), str(unit)],
                            capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode != 0
    assert result.stdout == "", "the service ran as the caller instead of being refused"
    assert "nobody" in result.stderr


# --- tcp_forward.py ------------------------------------------------------------------------------

@pytest.fixture
def echo_port() -> Iterator[int]:
    port = free_port()
    server = socket.create_server(("127.0.0.1", port))
    stop = threading.Event()

    def serve() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            with conn:
                while chunk := conn.recv(65536):
                    conn.sendall(chunk)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield port
    stop.set()
    server.close()
    thread.join(timeout=5)


@pytest.fixture
def forward(echo_port: int) -> Iterator[tuple[int, int]]:
    """(a port carried to the echo server, a port carried to a target that refuses)."""
    port = free_port()
    dead = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(HELPERS / "tcp_forward.py"),
         f"127.0.0.1:{port}=127.0.0.1:{echo_port}", f"127.0.0.1:{dead}=127.0.0.1:1"],
        stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "ready", "the forwarder never said it was listening"
    try:
        yield port, dead
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_a_connection_is_carried_both_ways_whole(forward: tuple[int, int]) -> None:
    payload = os.urandom(1 << 20)
    received = bytearray()
    with socket.create_connection(("127.0.0.1", forward[0]), timeout=10) as conn:
        sender = threading.Thread(target=lambda: (conn.sendall(payload), conn.shutdown(socket.SHUT_WR)))
        sender.start()
        while chunk := conn.recv(65536):
            received += chunk
        sender.join(timeout=10)

    assert bytes(received) == payload


def test_a_target_that_refuses_closes_the_client_instead_of_hanging(forward: tuple[int, int]) -> None:
    with socket.create_connection(("127.0.0.1", forward[1]), timeout=10) as conn:
        conn.settimeout(10)
        started = time.monotonic()
        assert conn.recv(1) == b""
        assert time.monotonic() - started < 10
