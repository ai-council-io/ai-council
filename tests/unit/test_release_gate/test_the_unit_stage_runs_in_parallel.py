"""The release gate's unit stage runs the suite on a fixed number of workers (KC-2.25).

The release gate runs `run-tests.sh unit` second, and that stage is the gate's slowest: 23 642
tests, 1 895 s serially (2026-09-23). It now passes `-n ${PYTEST_WORKERS:-4} --dist worksteal` to
pytest-xdist. The number is fixed, never `auto` by default: several sessions share one machine, and
`auto` takes every core. `all` stays serial — it carries the integration tests, whose containers would
be started once per worker.

Held by EXECUTING a copy of the real script with a stand-in `uv` that records what it was asked to
run, not by matching the script's text: the flag is judged where pytest would receive it.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "run-tests.sh"

_FAKE_UV = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$FAKE_UV_ARGS"
"""


def _pytest_args(tmp_path: Path, mode: str, **env: str) -> list[str]:
    """What the script hands `uv run` in ``mode`` — from a copy of the real file, so an edit of it
    is what this reads; no diagram-validator checkout beside the copy, so that step skips."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(SCRIPT, scripts / "run-tests.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(_FAKE_UV)
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)
    args_file = tmp_path / "args"
    run_env = {k: v for k, v in os.environ.items() if k != "PYTEST_WORKERS"}
    run_env.update({"PATH": f"{bin_dir}:{run_env.get('PATH', '')}", "FAKE_UV_ARGS": str(args_file), **env})
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(scripts / "run-tests.sh"), mode], cwd=str(tmp_path),
        capture_output=True, text=True, timeout=60, check=False, env=run_env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return args_file.read_text().split("\n")[:-1]


def _workers(args: list[str]) -> str | None:
    return args[args.index("-n") + 1] if "-n" in args else None


def test_the_unit_stage_runs_on_four_workers_by_default(tmp_path: Path) -> None:
    args = _pytest_args(tmp_path, "unit")
    assert args[:3] == ["run", "pytest", "tests/unit/"], args
    assert _workers(args) == "4", args


def test_an_idle_worker_takes_work_from_a_busy_one(tmp_path: Path) -> None:
    """`worksteal`, not the default `load`: the suite ends in tests a minute or two long each,
    and `load` let one worker run them while the others waited (measured in run-tests.sh)."""
    args = _pytest_args(tmp_path, "unit")
    assert "--dist" in args, args
    assert args[args.index("--dist") + 1] == "worksteal", args


@pytest.mark.parametrize("workers", ["2", "0"], ids=["fewer", "serial"])
def test_the_number_of_workers_is_the_operator_s(tmp_path: Path, workers: str) -> None:
    assert _workers(_pytest_args(tmp_path, "unit", PYTEST_WORKERS=workers)) == workers


def test_all_stays_serial_for_the_integration_containers(tmp_path: Path) -> None:
    args = _pytest_args(tmp_path, "all")
    assert args[:3] == ["run", "pytest", "tests/"], args
    assert _workers(args) is None, args
