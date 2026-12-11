"""A smoke leg that gates itself on the smoke's variable under the WRONG NAME never runs.

Measured 2026-09-18. `agent-state-leg.sh` (leg 16v) gated itself on `${PROJECT_NAME:-}`; the smoke
names its project in `SMOKE_PROJECT_NAME` and assigns `PROJECT_NAME` nowhere. So on every gate run
the leg printed

    WARN  no token or project name for the agent-state leg
          sections 3 and 11 must have run first; per-agent hook state is UNVERIFIED

and returned without testing anything — while reading, in the gate's own output, exactly like a leg
that had considered the case and found the stand unable to provide it. The leg had been seen red by
hand, which is what made the silence convincing: its assertions worked, the gate simply never
reached them.

This is the biased-skip shape the base already records: **a declared skip is honest only when its
condition is about the STAND.** A condition about a variable NAME correlates perfectly with "this
leg never runs", and no discipline inside the leg can see it.

## What this checks, and what it deliberately does not

It flags one shape: a leg reads `X`, the smoke never assigns `X`, and the smoke DOES assign a name
that differs from `X` only by the `SMOKE_` prefix. That is the near miss — the author reached for
the smoke's value and typed the other name.

It does NOT flag a variable nobody sets at all. Several legs legitimately read an operator input
(`SMOKE_JAEGER_URL`, `SMOKE_REPO_HOST_PATH`, `AI_COUNCIL_JWT_SECRET`) that is unset on an ordinary
stand, and each declares its own skip for that case. Those are indistinguishable from the defect by
shape, so flagging them would make this gate noisy and it would be edited until it refused nothing.
The blind spot is stated rather than papered over: a leg reading a variable that exists under NO
name anywhere is not caught here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
INTERNAL = REPO / "scripts" / "internal"
SMOKE = INTERNAL / "e2e-smoke.sh"

_READ = re.compile(r"\$\{([A-Z][A-Z0-9_]{2,})(?::-[^}]*)?\}")
_ASSIGNED = re.compile(r"^\s*(?:export\s+|local\s+)?([A-Z][A-Z0-9_]{2,})=", re.MULTILINE)


def _legs() -> list[Path]:
    return sorted(INTERNAL.glob("*-leg.sh"))


def test_there_are_legs_to_judge() -> None:
    """The control: a glob that matches nothing passes every assertion below."""
    assert len(_legs()) >= 3, "the leg population came out empty — the glob is wrong"


def test_the_smoke_assigns_names_a_leg_could_miss() -> None:
    """The second control: the near-miss rule needs SMOKE_-prefixed state to exist at all."""
    assigns = set(_ASSIGNED.findall(SMOKE.read_text(encoding="utf-8")))
    assert any(n.startswith("SMOKE_") for n in assigns)


@pytest.mark.parametrize("leg", _legs(), ids=lambda p: p.name)
def test_no_leg_gates_itself_on_the_smoke_s_variable_under_the_wrong_name(leg: Path) -> None:
    text = leg.read_text(encoding="utf-8")
    smoke_assigns = set(_ASSIGNED.findall(SMOKE.read_text(encoding="utf-8")))
    own = set(_ASSIGNED.findall(text))

    near_misses = sorted(
        (name, other)
        for name in set(_READ.findall(text))
        if name not in own and name not in smoke_assigns
        for other in (f"SMOKE_{name}", name.removeprefix("SMOKE_"))
        if other != name and other in smoke_assigns
    )

    assert not near_misses, (
        f"{leg.name} reads {[n for n, _ in near_misses]}, which the smoke never assigns — while "
        f"assigning {[o for _, o in near_misses]}. A leg gated on a name nobody sets declares a "
        f"skip on EVERY run and reads like one that considered the case; measured on leg 16v, "
        f"which had never executed in the gate"
    )
