"""SIGTERM — the stop systemd and docker send — ends the bridge through its own shutdown.

Dying by the signal skips ``serve``'s shutdown (a running turn gets no terminal row) and makes
``uv run`` report a failure, which leaves a stopped systemd unit ``failed``.

The bridge runs in a child process, because the signal has to reach a real process: in this
one it would end the test run itself on a bridge without the handler.
"""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path

from claude_bridge.turn_lifecycle import BRIDGE_SHUTTING_DOWN

_LISTENING = "Claude bridge listening"
_MAIN_RETURNED = "main returned"
_SIGTERM_LOGGED = "SIGTERM received"
_START_DEADLINE_S = 60.0
_STOP_DEADLINE_S = 30.0

# The bridge's real entry point (what ``python -m claude_bridge.main`` runs) on an ephemeral port.
# Only the boot probe of the gateway is skipped (there is no gateway here), and stop_all is
# wrapped to say it ran and with what reason.
_CHILD = f"""
from claude_bridge import main as bridge
from claude_bridge.turn_lifecycle import TurnRegistry

async def no_gateway_probe(self) -> None:
    return None

real_stop_all = TurnRegistry.stop_all

async def recorded_stop_all(self, reason: str) -> None:
    print("stop_all:", reason, flush=True)
    await real_stop_all(self, reason)

bridge.BridgeServer._verify_persistence_auth = no_gateway_probe
TurnRegistry.stop_all = recorded_stop_all
bridge.main()
print({_MAIN_RETURNED!r}, flush=True)
"""


def _read_until(proc: subprocess.Popen[str], marker: str, deadline_s: float) -> str:
    assert proc.stdout is not None
    seen: list[str] = []
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        end = time.monotonic() + deadline_s
        while time.monotonic() < end:
            if not sel.select(timeout=max(0.0, end - time.monotonic())):
                break
            line = proc.stdout.readline()
            if not line:
                break
            seen.append(line)
            if marker in line:
                return "".join(seen)
    raise AssertionError(f"the bridge never printed {marker!r}; output:\n{''.join(seen)}")


def _stop_with(sig: signal.Signals, tmp_path: Path) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AI_COUNCIL_BRIDGE_")}
    env |= {
        "AI_COUNCIL_BRIDGE_JWT_SECRET": "test-secret-at-least-32-bytes-long-xxxxx",
        "AI_COUNCIL_BRIDGE_WAL_PATH": ":memory:",
        "AI_COUNCIL_BRIDGE_HOST": "127.0.0.1",
        "AI_COUNCIL_BRIDGE_PORT": "0",
        "AI_COUNCIL_BRIDGE_LOG_FILE": str(tmp_path / "bridge.log"),
    }
    proc = subprocess.Popen(  # noqa: S603 — our own interpreter running a fixed script
        [sys.executable, "-c", _CHILD],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
    )
    try:
        before = _read_until(proc, _LISTENING, _START_DEADLINE_S)
        proc.send_signal(sig)
        after, _ = proc.communicate(timeout=_STOP_DEADLINE_S)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return proc.returncode, before + after


def test_sigterm_runs_the_shutdown_and_exits_zero(tmp_path: Path) -> None:
    returncode, output = _stop_with(signal.SIGTERM, tmp_path)
    assert returncode == 0, f"exit {returncode} after SIGTERM; output:\n{output}"
    assert f"stop_all: {BRIDGE_SHUTTING_DOWN}" in output, output
    assert _SIGTERM_LOGGED in output, output
    assert _MAIN_RETURNED in output, output


def test_sigint_keeps_its_own_path_and_is_not_reported_as_sigterm(tmp_path: Path) -> None:
    returncode, output = _stop_with(signal.SIGINT, tmp_path)
    assert f"stop_all: {BRIDGE_SHUTTING_DOWN}" in output, output
    assert _SIGTERM_LOGGED not in output, output
    assert returncode != 0, f"Ctrl-C ends with KeyboardInterrupt, not a clean exit; output:\n{output}"
