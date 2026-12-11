"""The never-awaited gate must not mark tests outside the directory that arms it.

``pytest_collection_modifyitems`` is a SESSION hook. A conftest that exports one
does not get its own directory's items — it gets every item pytest collected in
the run. So arming the gate in ``tests/unit/test_mcp/conftest.py`` armed it for
the entire suite, and the whole-suite run of 2026-09-08 failed two tests in
``api_gateway`` and ``test_orchestrator`` on unraisables that belong to neither
directory nor to either change.

That is the failure the gate's own docstring warns about — "a red in the wrong
file is exactly how a gate gets switched off by the next person" — arriving
through the arming rather than through the attribution.

The check runs the REAL conftest in a subprocess rather than fabricating pytest
items, because the defect is in what pytest hands the hook, and a fabricated item
list is written by whoever holds the belief about it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GATED_DIR = REPO_ROOT / "tests" / "unit" / "test_mcp"


def _run_probe(*extra_paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            str(GATED_DIR),
            *(str(path) for path in extra_paths),
            "-k",
            "the_gate_probe",
            "-q",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_test_outside_the_gated_directory_is_not_marked(tmp_path: Path) -> None:
    probe = tmp_path / "test_outside_the_gate_probe.py"
    probe.write_text(
        "def test_the_gate_probe(request):\n"
        "    marks = [m.args for m in request.node.iter_markers('filterwarnings')]\n"
        "    assert marks == [], f'the gate escaped its directory: {marks}'\n",
    )

    done = _run_probe(probe)

    assert done.returncode == 0, done.stdout[-2000:]


def test_control_a_test_inside_the_gated_directory_is_marked() -> None:
    """Without this, a gate that marks NOTHING passes the case above.

    The probe is written into the gated directory itself and removed afterwards:
    the subject is which items the hook reaches, and a probe placed anywhere else
    cannot answer that.
    """
    probe = GATED_DIR / "test_inside_the_gate_probe.py"
    probe.write_text(
        "def test_the_gate_probe(request):\n"
        "    marks = {m.args[0] for m in request.node.iter_markers('filterwarnings')}\n"
        "    assert marks == {\n"
        "        'error::RuntimeWarning',\n"
        "        'error::pytest.PytestUnraisableExceptionWarning',\n"
        "    }, f'the gate is not armed where it is declared: {marks}'\n",
    )
    try:
        done = _run_probe()
    finally:
        probe.unlink()

    assert done.returncode == 0, done.stdout[-2000:]
