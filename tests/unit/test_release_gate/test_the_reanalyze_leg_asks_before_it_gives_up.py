"""Smoke leg 16r asks the search at least once, whatever its budget.

2026-11-13, the release gate: `test_the_smoke_fails_when_the_product_is_broken.py` runs the leg with
`SMOKE_REANALYZE_BUDGET=1`, and under the gate's load it printed

    FAIL  reanalyze[disappears]: ... still in the graph 1s after its file was deleted (search: unreadable)

while the same test passed alone. `_reanalyze_wait_for` checked its whole-second deadline BEFORE the
first question, so when the second boundary fell between computing the deadline and the loop's first
check, the loop ran zero times and printed its initial `unreadable` as if a search had answered it.

The clock is made to advance one second per `date` call here, which is exactly that ordering, made
deterministic. Seen red on the leg before the fix: it printed `unreadable` and asked nothing.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "reanalyze-leg.sh"


def _wait_for(tmp_path: Path, answer: str, want: str) -> tuple[str, int]:
    """Run the real `_reanalyze_wait_for` with a 1 s budget on a clock that jumps a second per read."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    clock = tmp_path / "clock"
    clock.write_text("1000")
    fake_date = bin_dir / "date"
    fake_date.write_text(textwrap.dedent(f"""\
        #!/bin/bash
        now=$(cat {clock}); echo $((now + 1)) > {clock}; echo "$now"
        """))
    fake_date.chmod(0o755)
    asked = tmp_path / "asked"
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        export PATH={bin_dir}:$PATH
        BASE=http://stub
        smoke_curl() {{ echo x >> {asked}; printf '%s' '{answer}'; }}
        sleep() {{ :; }}
        source {LEG}
        _reanalyze_wait_for project Klass {want} 1
        """))
    result = subprocess.run(  # noqa: S603 — fixed argv: bash and a script this test wrote
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    questions = len(asked.read_text().splitlines()) if asked.exists() else 0
    return result.stdout.strip().splitlines()[-1], questions


def test_a_one_second_budget_still_asks_and_reports_what_it_was_told(tmp_path: Path) -> None:
    printed, questions = _wait_for(tmp_path, '{"results": []}', "no")

    assert questions >= 1, "the leg gave up without asking the search once"
    assert printed == "no", f"the leg printed {printed!r}, not the answer the search gave"


def test_an_answer_that_never_comes_is_reported_as_the_last_one_seen(tmp_path: Path) -> None:
    """The control: a class that stays listed is reported as listed once the budget is spent."""
    printed, questions = _wait_for(tmp_path, '{"results": [{"name": "Klass"}]}', "no")

    assert questions >= 1
    assert printed == "yes"
