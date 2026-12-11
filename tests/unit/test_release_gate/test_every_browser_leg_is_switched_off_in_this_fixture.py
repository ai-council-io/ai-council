"""No browser leg may run inside this offline suite — and the population is DERIVED.

Leg 16g guarded itself by asking the API for a package graph. This fixture answers
that question (it is built to, for the ego-graph scenarios), so the guard could not
tell a scripted API from the product: a real browser launched inside an offline unit
test, 16 tests failed and the run took 26 minutes. The repair was a switch, because a
switch is not derived from data a fixture can imitate.

Leg 16h then repeated it exactly — 96 seconds instead of 38, and a leaked warning —
because the switch has to be added to the fixture BY HAND, once per leg, and the
second author did not know the first line existed.

So the subject here is not any leg. It is that **the switches this fixture sets keep
up with the legs that exist**, with the leg population read off the filesystem rather
than restated. A leg added next month fails this on the day it is added, which is the
only moment anybody is looking.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEGS = REPO / "scripts" / "internal"
FIXTURE = Path(__file__).with_name("test_the_smoke_fails_when_the_product_is_broken.py")

#: Honoured by every browser leg, so setting it once covers all of them.
SHARED_SWITCH = "SMOKE_BROWSER_LEG"

SMOKE = LEGS / "e2e-smoke.sh"


def _called_at_top_level(function: str) -> bool:
    """Is this leg invoked with nothing in front of it?

    The distinction is the whole predicate, and it is derivable rather than
    remembered. A leg called at column 0 runs on EVERY scenario, so its own switch
    is the only thing between this fixture and a real browser. A leg called from
    inside another leg (`browser_transcript_leg` sits within the workspace leg)
    already has that leg's switch in front of it, and demanding a second one would
    fail on a file that is not at risk — a gate that fires where nothing is wrong
    gets switched off, and then it is not guarding the case that is.
    """
    for line in SMOKE.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{function} ") or line.strip() == function:
            return True
    return False


def _browser_legs() -> list[Path]:
    legs = sorted(LEGS.glob("browser-*-leg.sh"))
    # An empty population makes every assertion below vacuous while the file still
    # reports green — the exact failure this suite exists to catch.
    assert legs, "no browser legs found; this test is measuring the wrong directory"
    return legs


def _switches_read_by(leg: Path) -> set[str]:
    return set(re.findall(r"\$\{(SMOKE_[A-Z_]+)", leg.read_text(encoding="utf-8")))


def test_every_browser_leg_can_be_switched_off_at_all() -> None:
    for leg in _browser_legs():
        switches = _switches_read_by(leg)
        assert switches, f"{leg.name} reads no SMOKE_* switch — it cannot be turned off"


def test_every_browser_leg_is_switched_off_in_this_fixture() -> None:
    fixture = FIXTURE.read_text(encoding="utf-8")
    silenced = {
        name
        for name, value in re.findall(r'"(SMOKE_[A-Z_]+)":\s*"(0|1)"', fixture)
        if value == "0"
    }
    if SHARED_SWITCH in silenced:
        return
    at_risk = [
        leg for leg in _browser_legs()
        if _called_at_top_level(leg.stem.replace("-", "_"))
    ]
    # Never an empty population: with none of them called at top level this test
    # would pass by having nothing to say.
    assert at_risk, "no browser leg is invoked at top level; check the smoke's call sites"
    for leg in at_risk:
        switches = _switches_read_by(leg)
        assert switches & silenced, (
            f"{leg.name} is not switched off in the offline gate fixture — it will "
            f"launch a real browser there. Set one of {sorted(switches)} to '0' in "
            f"{FIXTURE.name}, or set {SHARED_SWITCH} once for all of them."
        )
