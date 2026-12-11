"""Gives the promtool alert-rule cases a trigger inside the normal unit suite.

## What this does NOT do

It does not check that the rules are the RIGHT rules — only that each case file's
assertions hold. And it cannot run without docker: promtool ships in the
prometheus image rather than on the host, so this SKIPS, declaring the skip, when
docker is absent. A skip is not a pass.

## Why it shells out instead of running promtool itself

The e2e gate already runs these cases (`run_alert_rule_tests` in
`scripts/run-tests.sh`, first leg of `run-tests.sh e2e`). This file invokes that
same implementation through `run-tests.sh alerts` rather than repeating it.

The reason is measured, 2026-09-10. An earlier version of this file ran its own
copy of promtool over its own directory of cases (`prometheus-rules/tests/`),
while `run_alert_rule_tests` read the established one (`prometheus-rules-tests/`).
A rule was rewritten, the case in the established directory went stale, and the
two callers disagreed: 21 077 unit tests passed — this file among them — and the
e2e gate failed on the same rules minutes later. Two implementations of one idea,
and the green one was the one everybody ran first.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_CASES_DIR = _ROOT / "infrastructure" / "configs" / "prometheus-rules-tests"
_RUNNER = _ROOT / "scripts" / "run-tests.sh"


def test_there_is_at_least_one_case_file() -> None:
    """Non-emptiness floor: `run_alert_rule_tests` refuses an empty roster, but a
    directory that lost its cases some other way would make the run below trivial,
    and trivial reads exactly like passing."""
    assert sorted(_CASES_DIR.glob("*_test.yml")), f"no case files under {_CASES_DIR}"


def test_promtool_accepts_every_alert_rule_case() -> None:
    if shutil.which("docker") is None:
        import pytest

        pytest.skip("docker not on PATH — promtool alert-rule cases NOT run")
    done = subprocess.run(  # noqa: S603
        ["bash", str(_RUNNER), "alerts"],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=300, cwd=_ROOT,
    )
    assert done.returncode == 0, (
        "promtool rejected at least one alert-rule case:\n"
        f"{done.stdout}\n{done.stderr}"
    )
    assert "Testing Prometheus alert rules" in done.stdout, (
        "the leg did not report which files it tested — it may have skipped "
        f"silently:\n{done.stdout}\n{done.stderr}"
    )
