"""The dead sign-in cell must be dead on THIS machine, whatever the machine signs in with.

Section 16w runs one chat turn with a throwaway ``CLAUDE_CONFIG_DIR`` holding the credential shape
a refused refresh leaves behind — both tokens empty, ``expiresAt`` 0 — and expects the CLI to fail
with the sign-in error. It held on the stand it was written on (a subscription sign-in read from
that file) and failed on 2026-12-11/12 on a machine whose shell exports ``ANTHROPIC_BASE_URL`` and
``ANTHROPIC_AUTH_TOKEN``: the CLI took the gateway road instead of the dead file and answered
"ok" in 1.7 s, so three markers reddened over a product that was behaving correctly — the cell
was never dead.

Preparation that erases the case is the defect: the dead cell must clear the routing and auth
settings of the machine's own sign-in, so the credential file it stages is the one the CLI reads.
The control is the opposite and must keep them — its whole purpose is the machine's own road.

Measured by hand, same driver, 2026-12-12: with the gateway settings left in place the dead cell
answered ``turn_complete`` with text ``ok`` in 1.72 s; with ``ANTHROPIC_BASE_URL`` and
``ANTHROPIC_AUTH_TOKEN`` removed it reported ``Failed to authenticate: OAuth session expired and
could not be refreshed`` — one error frame — in 0.63 s.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "chat-signin-leg.sh"

#: Variables that make the CLI bypass the credential file of ``CLAUDE_CONFIG_DIR``.
GATEWAY = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")


def _cell(text: str, cell: str) -> str:
    """The call that drives ``cell`` — its line and the continuation lines under it."""
    marker = f'_chat_signin_drive "$tmp/{cell}"'
    rest = text[text.index(marker):].splitlines()
    block = [rest[0]]
    for line in rest[1:]:
        block.append(line)
        if not line.rstrip().endswith("\\"):
            break
    return "\n".join(block)


def problems(text: str) -> list[str]:
    """What is wrong with `text` as this leg, from this rule's point of view."""
    found: list[str] = []
    dead = _cell(text, "mcp-dead")
    control = _cell(text, "mcp-control")
    for name in GATEWAY:
        if f"-u {name}" not in dead:
            found.append(
                f"the dead cell leaves {name} in the environment, so the CLI takes the "
                "gateway road instead of the dead credential file"
            )
        if f"-u {name}" in control:
            found.append(
                f"the control cell clears {name}, so it stops testing the machine's own sign-in"
            )
    return found


def test_the_dead_cell_is_dead_on_this_machine() -> None:
    assert not problems(LEG.read_text(encoding="utf-8"))


class TestTheGateSeesEachBreak:
    @pytest.fixture()
    def leg(self) -> str:
        return LEG.read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        ("name", "take_away"),
        [(name, f"-u {name}") for name in GATEWAY],
        ids=[f"dead-cell-keeps-{name.lower()}" for name in GATEWAY],
    )
    def test_a_dead_cell_that_is_not_dead_is_red(self, leg: str, name: str, take_away: str) -> None:
        dead = _cell(leg, "mcp-dead")
        assert take_away in dead, "the leg does not clear it today — the mutation would not apply"
        broken = leg.replace(dead, dead.replace(take_away + " ", ""), 1)
        assert any("the dead cell leaves" in problem for problem in problems(broken)), problems(broken)

    def test_a_control_that_stops_being_the_machine_s_is_red(self, leg: str) -> None:
        control = _cell(leg, "mcp-control")
        broken = leg.replace(control, control + " -u ANTHROPIC_BASE_URL", 1)
        assert any("the control cell clears" in problem for problem in problems(broken)), problems(broken)
