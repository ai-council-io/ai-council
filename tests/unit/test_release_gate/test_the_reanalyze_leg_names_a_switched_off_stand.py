"""Leg 16r names a stand whose auto-reanalysis switch is off: there it neither passes nor fails reanalysis.

Since the owner's decision of 2026-10-30 the gateway answers a per-file reanalysis request 202
"ignored / auto-reanalysis disabled" by default — the switch that already ignored the Stop hook's batch
covers the per-file road too (`tests/unit/api_gateway/routes/test_the_reanalysis_switch_covers_the_per_file_road.py`).
A leg that knew only "accepted" read that answer as a broken gateway: FAIL reanalyze[accepted] on every
stand built from the shipped compose. It now says what the stand decided, as leg 16x does for the batch.

Driven for real: the leg sourced under the smoke's own `set -euo pipefail`, with the smoke's own `c` and
`warn` cut from `e2e-smoke.sh`, and a stub `smoke_curl` answering with the body the ROUTE returns — taken
by calling the route, so the stub cannot drift from it.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import pytest
from api_gateway.config import settings
from api_gateway.routes import reanalyze as reanalyze_route
from api_gateway.schemas.reanalyze import ReanalyzeFileRequest
from starlette.requests import Request

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "reanalyze-leg.sh"
SMOKE = REPO / "scripts" / "internal" / "e2e-smoke.sh"


def _smoke_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{.*?^\}}", SMOKE.read_text(encoding="utf-8"), re.S | re.M)
    assert match, f"e2e-smoke.sh no longer defines {name}()"
    return match.group(0)


def _switched_off_body(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(settings, "auto_reanalysis_enabled", False)
    answer = asyncio.run(reanalyze_route.reanalyze_file(
        "p1", ReanalyzeFileRequest(file_path="a.py"), Request({"type": "http"}),
    ))
    return json.dumps(answer.model_dump(), separators=(",", ":"))


_STUB_CURL = r"""
smoke_curl() {
  local url="${!#}" with_code=0 arg
  for arg in "$@"; do [ "$arg" = "-w" ] && with_code=1; done
  case "$url" in
    */reanalyze-file) printf '%s' "$STUB_BODY"; [ "$with_code" = 1 ] && printf '\n%s' "$STUB_CODE" ;;
    */analysis/job-1) printf '%s' "$STUB_JOB" ;;
    *) printf '{}' ;;
  esac
  return 0
}
"""


def _run_leg(tmp_path: Path, body: str, code: str, job: str = "{}") -> tuple[str, Path]:
    fixture = tmp_path / "fixture"
    (fixture / "inventory").mkdir(parents=True)
    script = "\n".join([
        "set -euo pipefail",
        'BASE=http://stub PASS=0 FAIL=0 WARN=0 ERRORS="" WARNINGS=""',
        _smoke_function("c"), _smoke_function("warn"), _STUB_CURL,
        f'source "{LEG}"',
        'reanalyze_leg p1',
        'echo "COUNTS pass=$PASS fail=$FAIL"',
    ])
    done = subprocess.run(  # noqa: S603 — bash on a script this test wrote
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin", "SMOKE_REPO_HOST_PATH": str(fixture), "SMOKE_REANALYZE_BUDGET": "1",
             "STUB_BODY": body, "STUB_CODE": code, "STUB_JOB": job},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout, fixture / "inventory"


def test_a_switched_off_stand_is_named_and_neither_passes_nor_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, inventory = _run_leg(tmp_path, _switched_off_body(monkeypatch), "202")

    assert "WARN  reanalyze: this stand runs no per-file reanalysis (auto-reanalysis disabled)" in out, out
    assert "COUNTS pass=0 fail=0" in out, out
    assert list(inventory.iterdir()) == [], "the probe module the leg wrote is left in the fixture"


def test_a_gateway_that_could_not_take_the_request_still_fails(tmp_path: Path) -> None:
    """The control: only the switch's own answer is a skip; a refusal of another kind stays red."""
    out, inventory = _run_leg(tmp_path, '{"detail":"Analysis worker is not available"}', "503")

    assert "FAIL  reanalyze[accepted]: POST reanalyze-file answered HTTP 503" in out, out
    assert "COUNTS pass=0 fail=1" in out, out
    assert list(inventory.iterdir()) == []


def test_an_accepted_notification_whose_analysis_failed_fails_the_smoke(tmp_path: Path) -> None:
    out, inventory = _run_leg(
        tmp_path, '{"status":"accepted","job_id":"job-1"}', "202",
        '{"status":"FAILED","error_message":"L3 could not read the project"}',
    )

    assert "FAIL  reanalyze[completed]: analysis job-1 reported FAILED — L3 could not read the project" in out
    assert "COUNTS pass=1 fail=1" in out, out
    assert list(inventory.iterdir()) == []
