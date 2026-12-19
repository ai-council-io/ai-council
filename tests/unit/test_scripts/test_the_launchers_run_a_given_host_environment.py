"""The host processes' launchers run from a given environment without touching uv (OC-7.11).

A Council installed without a checkout has no pyproject.toml and no source: its units name the
environment scripts/host_runtime.py built from what the stack serves (AI_COUNCIL_HOST_VENV), and the
launcher must exec that environment's program as it is — a `uv sync` there fails, and would mean
the launcher still believes it runs in a checkout. In a checkout (no AI_COUNCIL_HOST_VENV) the
launchers keep syncing with uv: that arm is the control.

Each launcher is RUN from a temporary root holding it and an infrastructure/.env, with a fake uv
and a fake environment whose programs record how they were called.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_RECORD = '#!/bin/sh\necho "$(basename "$0") $*" >> "$CALLS"\n'


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _run(tmp_path: Path, launcher: str, *, host_venv: bool) -> list[str]:
    root = tmp_path / "set"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(_REPO / "scripts" / launcher, root / "scripts" / launcher)
    (root / "infrastructure").mkdir()
    (root / "infrastructure" / ".env").write_text("AI_COUNCIL_JWT_SECRET=" + "s" * 40 + "\n")
    tools = tmp_path / "bin"
    for name in ("uv", "npx", "node", "npm", "claude"):
        _executable(tools / name, _RECORD)
    venv = tmp_path / "host-runtime" / "current" / "venv"
    for name in ("python", "council-agent"):
        _executable(venv / "bin" / name, _RECORD)
    calls = tmp_path / "calls"
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AI_COUNCIL_", "COUNCIL_"))}
    env.update(
        PATH=f"{tools}:{env['PATH']}",
        HOME=str(tmp_path / "home"),
        CALLS=str(calls),
        AI_COUNCIL_AGENT_JWT_TOKEN="agent-jwt",
    )
    if host_venv:
        env["AI_COUNCIL_HOST_VENV"] = str(venv)
    done = subprocess.run(
        ["bash", str(root / "scripts" / launcher)],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
        timeout=60,
    )
    lines = [line.strip() for line in calls.read_text().splitlines()] if calls.exists() else []
    assert done.returncode == 0 or lines, done.stderr
    return lines


@pytest.mark.parametrize(
    ("launcher", "program"),
    [
        ("start-bridge.sh", "python -m claude_bridge.main"),
        ("start-agent-job-worker.sh", "python -m agent_job_worker"),
        ("start-council-agent.sh", "council-agent"),
    ],
)
def test_a_given_environment_runs_as_it_is(tmp_path: Path, launcher: str, program: str) -> None:
    calls = _run(tmp_path, launcher, host_venv=True)
    assert program in calls, f"{launcher} did not run {program} from the given environment: {calls}"
    assert not [c for c in calls if c.startswith("uv ")], f"{launcher} asked uv for a checkout's venv: {calls}"


@pytest.mark.parametrize("launcher", ["start-bridge.sh", "start-agent-job-worker.sh"])
def test_a_checkout_still_syncs_its_venv(tmp_path: Path, launcher: str) -> None:
    calls = _run(tmp_path, launcher, host_venv=False)
    assert any(c.startswith("uv sync") for c in calls), calls
