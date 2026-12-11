"""The smoke runs the legs a build adds, and a leg it was asked for and could not run is a FAIL.

A build may carry smoke legs of its own for what it adds to the product (ADR-230). They reach the
open smoke through one variable, `SMOKE_MORE_LEGS`, read by `scripts/internal/smoke-more-legs.sh`;
the open smoke names no such leg itself. These tests source that file the way `e2e-smoke.sh` does
— under `set -euo pipefail`, with the smoke's `c`, `PASS`, `FAIL` and `ERRORS` — and drive it with
leg files written here.

The defect this exists to catch is silence: a leg named in the variable that never runs, or that
cannot run, reads exactly like a clean run of nothing. So every way a named leg can fail to run
must raise FAIL and name the file.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LIB = REPO / "scripts" / "internal" / "smoke-more-legs.sh"
SMOKE = REPO / "scripts" / "internal" / "e2e-smoke.sh"

_PRELUDE = f"""
set -euo pipefail
PASS=0 FAIL=0 ERRORS=""
c() {{ shift; echo "$*"; }}
source {LIB}
smoke_more_legs
echo "FAIL=$FAIL"
printf 'ERRORS=%b\\n' "$ERRORS"
"""


def _run(legs: str) -> str:
    done = subprocess.run(
        ["bash", "-c", _PRELUDE], env={"PATH": "/usr/bin:/bin", "SMOKE_MORE_LEGS": legs},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert done.returncode == 0, (done.stdout, done.stderr)
    return done.stdout


def _leg(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


def test_each_named_leg_is_run_by_the_function_named_after_it(tmp_path: Path) -> None:
    first = _leg(tmp_path, "first-leg.sh", 'first_leg() { echo "RAN first"; }\n')
    second = _leg(tmp_path, "second-thing-leg.sh", 'second_thing_leg() { echo "RAN second"; }\n')

    out = _run(f"{first} {second}")

    assert out.index("RAN first") < out.index("RAN second"), out
    assert "FAIL=0" in out, out


def test_nothing_named_runs_nothing_and_says_so(tmp_path: Path) -> None:
    out = _run("")

    assert "no legs added by this build" in out, out
    assert "FAIL=0" in out, out


def test_a_named_leg_that_is_not_there_is_a_fail(tmp_path: Path) -> None:
    missing = tmp_path / "gone-leg.sh"
    ran = _leg(tmp_path, "here-leg.sh", 'here_leg() { echo "RAN here"; }\n')

    out = _run(f"{missing} {ran}")

    assert "FAIL=1" in out, out
    assert f"more-legs[{missing}]" in out, out
    assert "RAN here" in out, "one missing leg must not stop the others"


def test_a_leg_that_defines_no_function_of_its_name_is_a_fail(tmp_path: Path) -> None:
    wrong = _leg(tmp_path, "misnamed-leg.sh", 'some_other_leg() { echo "RAN other"; }\n')

    out = _run(str(wrong))

    assert "FAIL=1" in out, out
    assert "misnamed_leg" in out, out
    assert "RAN other" not in out, out


def test_a_file_that_is_not_a_leg_is_a_fail(tmp_path: Path) -> None:
    helper = _leg(tmp_path, "helpers.sh", 'helpers() { echo "RAN helpers"; }\n')

    out = _run(str(helper))

    assert "FAIL=1" in out, out
    assert "RAN helpers" not in out, out


def test_a_function_left_by_an_earlier_leg_does_not_stand_in_for_a_missing_one(
    tmp_path: Path,
) -> None:
    """Two builds' legs of one name: the second file must define its own, not reuse the first's."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = _leg(tmp_path / "a", "same-leg.sh", 'same_leg() { echo "RAN a"; }\n')
    second = _leg(tmp_path / "b", "same-leg.sh", "# defines nothing\n")

    out = _run(f"{first} {second}")

    assert out.count("RAN a") == 1, out
    assert "FAIL=1" in out, out


def test_the_smoke_calls_it() -> None:
    """A seam the smoke never reaches is no seam: e2e-smoke.sh sources the file and calls it."""
    text = SMOKE.read_text(encoding="utf-8")
    assert 'source "$SCRIPT_DIR/smoke-more-legs.sh"' in text, "e2e-smoke.sh does not source it"
    assert "\nsmoke_more_legs\n" in text, "e2e-smoke.sh does not call smoke_more_legs"
