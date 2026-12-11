"""The pages leg (16g) and the browser probe it shares with the other browser legs.

WHAT THIS DOES NOT DO, first: launch a browser. The leg's PASS and FAIL branches run Playwright
against a live stand, so they are proven there — green on a clean stand, red under
`SMOKE_PAGES_BREAK=1` (see the leg's header). What an offline test CAN pin is every road that
ends before Playwright, because each of them must say out loud what went unchecked: a leg that
can fall silent is off everywhere and nobody notices (knowledge/note/d86b84cb, rule 4).

The leg is driven the way the smoke drives it: a real bash `source` of the real file, with only
the two printing helpers the smoke owns (`warn`, `c`) supplied.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "browser-pages-leg.sh"
PROBE = REPO / "scripts" / "internal" / "playwright-browser.sh"


def _run(tmp_path: Path, *, env: str, call: str) -> str:
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        BASE=http://stub
        SMOKE_ADMIN_EMAIL=admin@example.invalid
        SMOKE_ADMIN_PASSWORD=unused
        PASS=0; FAIL=0; ERRORS=""
        warn() {{ echo "WARN: $1"; echo "GLOSS: ${{2:-}}"; }}
        c() {{ shift; echo "$*"; }}
        {env}
        source {LEG}
        {call}
        echo "RC=$? PASS=$PASS FAIL=$FAIL"
    """))
    done = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
    )
    return done.stdout + done.stderr


@pytest.mark.parametrize("switch", ["SMOKE_PAGES_LEG", "SMOKE_BROWSER_LEG"])
def test_either_switch_turns_it_off_and_says_so(tmp_path: Path, switch: str) -> None:
    out = _run(tmp_path, env=f"export {switch}=0", call='browser_pages_leg "project-under-test"')
    assert "SKIP  browser pages leg (switched off)" in out
    assert "RC=0 PASS=0 FAIL=0" in out, "a switched-off leg neither passes nor fails anything"


def test_no_analysed_project_is_a_declared_skip(tmp_path: Path) -> None:
    out = _run(tmp_path, env="", call='browser_pages_leg ""')
    assert "WARN: no analysed project to open the pages of" in out
    assert "UNVERIFIED" in out, "the skip must name what went unchecked"
    assert "RC=0 PASS=0 FAIL=0" in out


def test_the_leg_returns_zero_on_every_road_it_can_take_offline(tmp_path: Path) -> None:
    # Under the smoke's `set -euo pipefail` a non-zero return ends the whole gate.
    for env, call in (
        ("export SMOKE_PAGES_LEG=0", 'browser_pages_leg "p"'),
        ("", 'browser_pages_leg ""'),
    ):
        assert "RC=0" in _run(tmp_path, env=env, call=call)


def test_the_probe_says_no_where_there_is_no_playwright(tmp_path: Path) -> None:
    """The known-answer row for the shared probe: an empty directory has no browser."""
    done = subprocess.run(  # noqa: S603
        ["bash", "-c", f"source {PROBE}; playwright_has_browser {tmp_path}; echo RC=$?"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert "RC=0" not in done.stdout, done.stdout + done.stderr


def test_every_browser_leg_uses_the_shared_probe_instead_of_a_copy() -> None:
    # Three legs carried the probe byte for byte until 2026-09-21. A leg that grows its own copy
    # again drifts from the others the first time the headless-shell layout changes.
    legs = sorted((REPO / "scripts" / "internal").glob("browser-*-leg.sh"))
    assert len(legs) >= 4, "the browser legs moved; this test is looking in the wrong place"
    for leg in legs:
        text = leg.read_text(encoding="utf-8")
        assert "playwright_has_browser" in text, f"{leg.name} does not use the shared probe"
        assert "chromium_headless_shell-" not in text, f"{leg.name} carries its own copy of the probe"
