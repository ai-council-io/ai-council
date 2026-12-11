"""The release gate checks the hook program (`council-hooks/`, HK-2) — formatting, clippy with L8's
size limits, and its tests, among them the ones that drive the bash hook libraries beside it — and
the one comparison that runs BOTH roads of an install on this machine (HK-7.50), which is a pytest
file because the archive road is served by the Python harness.

Gate 2/4 of the release gate calls `run-tests.sh hooks-program` after the bash 3.2 leg. Held by
EXECUTING a copy of the real script with a stand-in `cargo` and `uv`, as
`test_the_gate_runs_the_hooks_under_bash_3_2.py` does: what is judged is what they would receive.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

from tests.unit.test_hooks.detached_requests import path_without

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "run-tests.sh"

# A stand-in `cargo`: one line per call — where it ran, its job budget and its arguments — and a
# failure on the subcommand FAKE_CARGO_FAILS names.
_FAKE_CARGO = """#!/usr/bin/env bash
printf '%s|%s|%s\\n' "$(basename "$PWD")" "${CARGO_BUILD_JOBS:-}" "$*" >> "$FAKE_CARGO_CALLS"
[ "$1" = "${FAKE_CARGO_FAILS:-}" ] && { echo "$1 found problems" >&2; exit 1; }
exit 0
"""

# A stand-in `uv`: records the pytest call the leg makes, and fails on FAKE_UV_FAILS.
_FAKE_UV = """#!/usr/bin/env bash
printf '%s|%s|%s\\n' "uv" "" "$*" >> "$FAKE_CARGO_CALLS"
[ "${FAKE_UV_FAILS:-}" = "pytest" ] && { echo "the two roads disagree" >&2; exit 1; }
exit 0
"""


def _stand(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / "run-tests.sh")
    (tmp_path / "council-hooks").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("cargo", _FAKE_CARGO), ("uv", _FAKE_UV)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod((bin_dir / name).stat().st_mode | stat.S_IXUSR)
    return tmp_path, bin_dir


def _run(root: Path, path: str, **env: str) -> subprocess.CompletedProcess[str]:
    run_env = {k: v for k, v in os.environ.items() if k != "CARGO_BUILD_JOBS"}
    run_env.update({"PATH": path, "FAKE_CARGO_CALLS": str(root / "calls"), **env})
    return subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(root / "scripts" / "run-tests.sh"), "hooks-program"], cwd=str(root),
        capture_output=True, text=True, timeout=60, check=False, env=run_env,
    )


def _calls(root: Path) -> list[str]:
    path = root / "calls"
    return path.read_text().splitlines() if path.exists() else []


def test_the_leg_formats_lints_and_tests_in_the_crate_on_half_the_machine(tmp_path: Path) -> None:
    root, bin_dir = _stand(tmp_path)
    proc = _run(root, f"{bin_dir}:{os.environ['PATH']}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    half = str(max(1, (os.cpu_count() or 2) // 2))
    assert _calls(root) == [
        f"council-hooks|{half}|fmt --check",
        f"council-hooks|{half}|clippy --locked --all-targets -- -D warnings",
        f"council-hooks|{half}|test --locked",
        # The two roads of one install are compared here, on one machine (HK-7.50): the archive
        # road is Python, so this one test is run by the program's gate itself.
        "uv||run --frozen pytest -q "
        "tests/unit/test_hooks/test_the_two_install_roads_leave_the_same_report.py",
    ]


def test_a_failed_step_fails_the_leg_and_stops_it(tmp_path: Path) -> None:
    root, bin_dir = _stand(tmp_path)
    proc = _run(root, f"{bin_dir}:{os.environ['PATH']}", FAKE_CARGO_FAILS="clippy")
    assert proc.returncode != 0
    assert "clippy found problems" in proc.stderr, proc.stderr
    ran = [call.split("|")[2] for call in _calls(root)]
    assert ran == ["fmt --check", "clippy --locked --all-targets -- -D warnings"], ran


def test_without_cargo_the_leg_fails_and_names_what_to_install(tmp_path: Path) -> None:
    """The program is part of the product: an unchecked program is a broken gate, not a skip."""
    root, bin_dir = _stand(tmp_path)
    (bin_dir / "cargo").unlink()
    proc = _run(root, f"{bin_dir}:{path_without(frozenset({'cargo'}), tmp_path)}")
    assert proc.returncode != 0
    assert "FAIL" in proc.stderr and "rustup" in proc.stderr, proc.stderr
