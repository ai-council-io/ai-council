"""A port a test hands to a server in another process comes from ``tests/free_port.py`` (KC-2.25).

The release gate's unit stage runs on four pytest-xdist workers. The idiom the helper replaced —
bind port 0, read the number, close the socket, give the number to a subprocess — took the port
from the kernel's ephemeral range, where any other worker's ``bind(0)`` and any outgoing connection
on the machine may take it before the subprocess binds. It stood in twenty-three places and
cost a run its GitHub-tickets leg test (``Address already in use``).

Held two ways: the helper's own properties, and a walk of the test tree that refuses a new copy
of the idiom. What the walk cannot see: a port probed in another shape (``socket.create_server``,
a shell ``python -c``) or a fixed port number written into a test.
"""

from __future__ import annotations

import ast
import random
import socket
from pathlib import Path

import pytest

from tests import free_port as helper

TESTS = Path(__file__).resolve().parents[2]


def test_the_port_is_below_the_ephemeral_range() -> None:
    low = helper._ephemeral_low()  # noqa: SLF001 — the boundary is the property under test
    ports = [helper.free_port() for _ in range(20)]
    assert all(port < low for port in ports), (low, ports)
    with socket.socket() as probe:  # control: the replaced idiom answers from INSIDE that range
        probe.bind(("127.0.0.1", 0))
        probe.listen(1)
        assert probe.getsockname()[1] >= low


def test_workers_draw_from_slices_that_do_not_meet(monkeypatch: pytest.MonkeyPatch) -> None:
    slices = []
    for worker in ("gw0", "gw1", "gw2", "gw3"):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        slices.append(set(helper.worker_slice()))
    assert all(len(s) > 100 for s in slices)
    assert all(not (a & b) for i, a in enumerate(slices) for b in slices[i + 1:])


def test_a_port_someone_holds_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw7")
    monkeypatch.setattr(helper, "_cursor", {})
    monkeypatch.setattr(random, "randrange", lambda _n: 0)
    first = helper.worker_slice().start
    with socket.socket() as held:
        try:
            held.bind(("127.0.0.1", first))
        except OSError:
            pytest.skip(f"port {first} is taken by something else on this machine")
        held.listen(1)
        assert helper.free_port() == first + 1


def test_one_process_is_not_given_the_same_port_twice() -> None:
    ports = [helper.free_port() for _ in range(50)]
    assert len(set(ports)) == len(ports), ports


def _probes(source: str) -> list[int]:
    """Lines of ``<sock>.bind((<host>, 0))`` in a function that never calls ``listen``: a port
    learned, released and handed on. A function that listens keeps its socket and is not a probe."""
    found: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        calls = [
            (c.func.attr, c) for c in ast.walk(node)
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
        ]
        if any(attr == "listen" for attr, _ in calls):
            continue
        for attr, call in calls:
            if attr != "bind" or len(call.args) != 1:
                continue
            address = call.args[0]
            if (
                isinstance(address, ast.Tuple) and len(address.elts) == 2
                and isinstance(address.elts[1], ast.Constant) and address.elts[1].value == 0
            ):
                found.append(call.lineno)
    return found


def test_the_walk_sees_the_replaced_idiom_and_not_a_kept_socket() -> None:
    probe = (
        "def _free_port():\n"
        "    with socket.socket() as sock:\n"
        "        sock.bind(('127.0.0.1', 0))\n"
        "        return sock.getsockname()[1]\n"
    )
    kept = (
        "def serve():\n"
        "    server = socket.socket()\n"
        "    server.bind(('127.0.0.1', 0))\n"
        "    server.listen(1)\n"
    )
    assert _probes(probe) == [3]
    assert _probes(kept) == []


def test_no_test_learns_a_port_by_releasing_it() -> None:
    modules = [p for p in TESTS.rglob("*.py") if p.name != "free_port.py"]
    assert len(modules) > 1000, f"only {len(modules)} test modules found under {TESTS}"
    offenders = {
        str(path.relative_to(TESTS.parent)): lines
        for path in modules
        if (lines := _probes(path.read_text(encoding="utf-8")))
    }
    assert not offenders, (
        "these bind port 0, release it and hand the number on — another xdist worker or an "
        f"outgoing connection can take it first; use tests.free_port.free_port(): {offenders}"
    )
