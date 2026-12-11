"""A leg that needs a graph must be handed the project an analysis actually built.

## The defect this pins

``e2e-smoke.sh`` creates TWO projects and analyses exactly one of them. Legs 16g
and 16h were handed the other. Both then asked for a package graph, got a
truthful ``200`` with zero nodes, and reported the screen as unverified -- while
the same run's step 2.6c versioned a package-level ``DEPENDS_ON`` on the project
nobody looked at. Two facts that contradicted each other, and neither was wrong.

Nothing caught it, and nothing could: every hop behaved correctly, the guard's
own warning named "the analysed project", and both leg files say in their headers
that they run on "the project the analysis leg built". The belief even reached the
knowledge base as fact (``knowledge/note/7bef6aea``: *"PROJECT_ID_2 -- the
ANALYSED project"*), where a third author inherited it. An unlabelled variable
produced the same wrong answer in three people independently.

## What is asserted, and why it is code rather than prose

The structural half of the fix is that ``ANALYSED_PROJECT_ID`` is minted INSIDE the
``FINAL_STATUS = COMPLETED`` branch, so on every other path it does not exist and a
leg takes its declared skip. This file pins the half a future author can undo
without noticing: the argument at the call site.

That argument is a variable name in a function call -- CODE -- not a sentence, so
reading it with a pattern is sound. This project has measured what happens when a
regex is pointed at PROSE instead (``knowledge/note/c1c9713a``: one predicate
written minutes earlier against a known defect scored 1 of 3), which is exactly
why the assertion here stops at the call line and never tries to judge intent.

## The control

An extractor that matched every line would pass this file while proving nothing.
So ``smoke_own_project`` -- which legitimately takes the OTHER project, because
making the run the owner of the unanalysed one is its whole job -- must be found
by the same scan and must NOT be carrying ``ANALYSED_PROJECT_ID``. If that row ever agrees
with the subject rows, the pattern has stopped discriminating and the test says
so rather than going quietly green.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SMOKE = Path(__file__).resolve().parents[3] / "scripts" / "internal" / "e2e-smoke.sh"

#: ``name "${VAR:-}"`` -- the call shape every leg in this script uses.
_CALL = re.compile(r'^(\w+)\s+"\$\{(\w+)(?::-)?\}"', re.MULTILINE)

#: The project a leg needs when it is going to ask for a graph.
_ANALYSED = "ANALYSED_PROJECT_ID"


@pytest.fixture(scope="module")
def calls() -> list[tuple[str, str]]:
    return _CALL.findall(SMOKE.read_text(encoding="utf-8"))


def test_the_scan_finds_call_sites_at_all(calls: list[tuple[str, str]]) -> None:
    """Zero rows would make every assertion below vacuously true."""
    assert len(calls) >= 3, (
        f"the call-site pattern found {len(calls)} rows in {SMOKE.name}; "
        "it has stopped matching the script's own shape, so nothing below "
        "is being checked"
    )


def test_every_browser_leg_takes_the_analysed_project(
    calls: list[tuple[str, str]],
) -> None:
    legs = [(fn, arg) for fn, arg in calls if fn.startswith("browser_")]
    assert legs, (
        "no browser_*_leg call sites found — this file's subject has moved or "
        "been renamed, and it is silently checking nothing"
    )
    wrong = [(fn, arg) for fn, arg in legs if arg != _ANALYSED]
    assert not wrong, (
        "a browser leg is handed a project that may never have been analysed: "
        f"{wrong}. It will ask for a graph, receive a truthful 200 with zero "
        f"nodes, and report the screen UNVERIFIED. Pass ${_ANALYSED}, which "
        "exists only once an analysis has reached COMPLETED."
    )


def test_the_ownership_call_is_still_distinguishable(
    calls: list[tuple[str, str]],
) -> None:
    """CONTROL. Owning the smoke's projects takes the OTHER one on purpose.

    If this row ever carries the analysed id too, the assertion above has stopped
    separating anything: it would pass on a script where every call site was
    handed the same variable, including a wrong one.

    Until 2026-10-25 the row was section 17's `cleanup_project`; it now deletes what
    the run owns (smoke-projects.sh), and the call that takes the unanalysed project
    by name is the one that makes the run its owner.
    """
    owned = [(fn, arg) for fn, arg in calls if fn == "smoke_own_project"]
    assert owned, (
        "smoke_own_project has no matching call site — the control is gone, so "
        "the subject assertion is no longer known to discriminate"
    )
    assert any(arg != _ANALYSED for _, arg in owned), (
        f"every smoke_own_project call now carries ${_ANALYSED}; the pattern is "
        "matching indiscriminately and the check above proves nothing"
    )


def test_the_analysed_id_is_minted_once_and_from_the_analysed_project() -> None:
    """One producer, and it names the project section 12 actually posted.

    Two producers is how the two would start disagreeing about which project was
    analysed — silently, in the direction of whichever ran last.
    """
    text = SMOKE.read_text(encoding="utf-8")
    assigns = re.findall(rf'^\s*{_ANALYSED}=(\S+)', text, re.MULTILINE)
    assert assigns == ['"$PROJECT_ID"'], (
        f"expected exactly one assignment of {_ANALYSED} from $PROJECT_ID (the "
        f"project section 12 posts to /analysis); found {assigns}"
    )
