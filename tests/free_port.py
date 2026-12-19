"""A TCP port for a server a test starts in ANOTHER process — one no one else is about to take.

What it does not do: hold the port. Between this answer and the server's own ``bind`` the port is
free, and a process that picks the same number in that window still wins it. What the helper
changes is who could pick it. A test that keeps its listening socket in-process needs none of this
— bind port 0 and keep the socket.

The idiom it replaces — bind port 0, read the number, close, hand the number to a subprocess —
stood in twenty-three places in the test tree, and it races twice under pytest-xdist (KC-2.25). The
number comes from the kernel's ephemeral range, so in the hundreds of milliseconds before a Python
server binds it, another worker's ``bind(0)`` can be handed the same number, and so can any
outgoing connection on the machine, which takes its source port from the same range. Measured
2026-10-08: the full unit suite under ``-n 4 --dist worksteal`` lost one GitHub-tickets leg test
to a scripted GitHub that "never started", while the suite under the default scheduler had passed
twice. Its traceback ran through ``main()``, whose one line that can raise is the server's bind;
the line naming the exception was cut off by the leg, and a taken port reproduces the warning.

So the port comes from BELOW the ephemeral range, which neither ``bind(0)`` nor ``connect`` ever
uses, out of a slice of its own for each xdist worker, walked from a random start so that two
sessions running the same worker number rarely meet, never handing out the same number twice in
one process before the slice wraps. Each answer is checked by a bind on all addresses without
``SO_REUSEADDR``: a port a server, a connection or a ``TIME_WAIT`` still holds is skipped.
"""

from __future__ import annotations

import os
import random
import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_EPHEMERAL_RANGE = Path("/proc/sys/net/ipv4/ip_local_port_range")
_FALLBACK_EPHEMERAL_LOW = 32768
_LOWEST = 20000
_SLICES = 16

_cursor: dict[str, int] = {}


@contextmanager
def bound_unlistening_socket() -> Iterator[socket.socket]:
    """Reserve a loopback port that refuses connections until the caller starts listening."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock


def _ephemeral_low() -> int:
    try:
        return int(_EPHEMERAL_RANGE.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return _FALLBACK_EPHEMERAL_LOW


def _worker_index() -> int:
    match = re.fullmatch(r"gw(\d+)", os.environ.get("PYTEST_XDIST_WORKER", ""))
    return int(match.group(1)) % _SLICES if match else 0


def worker_slice() -> range:
    """The ports this process hands out: its worker's share of the range below the ephemeral one."""
    high = _ephemeral_low()
    if high - _LOWEST < _SLICES * 16:
        raise RuntimeError(
            f"the ephemeral port range starts at {high}, leaving too few ports below it for tests",
        )
    width = (high - _LOWEST) // _SLICES
    start = _LOWEST + _worker_index() * width
    return range(start, start + width)


def _is_free(port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind(("0.0.0.0", port))  # noqa: S104 — the servers tests start bind every address
        except OSError:
            return False
    return True


def free_port() -> int:
    """A port below the ephemeral range, free right now, not handed out before by this process."""
    ports = worker_slice()
    key = f"{ports.start}:{ports.stop}"
    offset = _cursor.get(key)
    if offset is None:
        offset = random.randrange(len(ports))  # noqa: S311 — spreads sessions, not a secret
    for _ in range(len(ports)):
        port = ports[offset % len(ports)]
        offset += 1
        if _is_free(port):
            _cursor[key] = offset
            return port
    raise RuntimeError(f"no free port in {ports.start}-{ports.stop - 1}")
