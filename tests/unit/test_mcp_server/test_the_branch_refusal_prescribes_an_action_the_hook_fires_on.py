"""The branch refusal names an action the hook is actually registered for.

`_branch_refusal` is read as an instruction — it is the only thing a blocked caller has —
so the action it prescribes has to be one the mechanism reacts to, and the CHEAPEST such
action rather than the first one the author thought of.

Until 2026-09-10 it said *edit a file*. `context.sh` is registered on `PostToolUse(Read)`
too, so a read was always sufficient; the edit was strictly stronger than the mechanism
needs. That extra strength is precisely what the caller who hit this refusal did not have:
the AI-chat bridge runs with its cwd inside a Council clone owned by root, where it can
read every file and write none. The refusal measured correctly and handed that caller the
one instruction it could not follow.

The shape is named in this base with three prior instances — see
`knowledge/note/29ec47e39e0941a78e7b66a9867765cc`, and `title_carries_subject`, which gave
109 authors advice their titles could never satisfy.

## Why this reads the installer rather than a list

The two sides of the seam are the hook REGISTRATION (which tools make `context.sh` run)
and the refusal TEXT (which tool it tells the caller to use). A test restating "the
remedy should say Read" would be written by whoever already believes it and would survive
the registration changing underneath it. This one derives the permitted vocabulary from
`HOOK_DEFS`: narrow `context.sh` back to `Write|Edit` tomorrow and the gate goes red,
which is the moment the advice becomes wrong.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.branch_placement import _branch_refusal

from tests.hook_table import registrations

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
ENFORCES = ()

HOOKS_ROOT = Path(__file__).resolve().parents[3] / "scripts" / "hooks"

#: The hook that delivers a file's context, as the installer names it since HK-3.2: a subcommand of
#: the hook program.
CONTEXT_HOOK = "council-hooks context"


def _matchers_for(hook: str) -> set[str]:
    """Every tool name that makes ``hook`` run, read off the table the installer EXECUTES
    (`tests/hook_table.py`) — not a regex over the file, which stopped matching the day the hook
    moved onto the program and left this gate measuring nothing."""
    return {tool for reg in registrations(HOOKS_ROOT) if reg.name == hook for tool in reg.matcher.split("|") if tool}


def _refusal_for(**kwargs: object) -> str:
    text = _branch_refusal(AnchorResolution(anchors=[], branch_unknown=True, **kwargs))  # type: ignore[arg-type]
    assert text is not None, "branch_unknown must produce a refusal; the fixture is wrong"
    return text


def test_the_registration_was_actually_read() -> None:
    """Anti-vacuum: an empty matcher set makes every check below pass on nothing."""
    tools = _matchers_for(CONTEXT_HOOK)
    assert len(tools) >= 2, (
        f"only {sorted(tools)} read off the installer's table for {CONTEXT_HOOK} — the reader no "
        "longer finds the hook, so this gate is measuring nothing"
    )


def test_read_is_what_makes_the_hook_run() -> None:
    """The premise the remedy rests on, taken from the installer and not from memory."""
    assert "Read" in _matchers_for(CONTEXT_HOOK), (
        f"{CONTEXT_HOOK} no longer runs on Read, so telling a caller to read a file would be "
        "advice that cannot work — change the remedy in _branch_refusal with this row"
    )


@pytest.mark.parametrize(
    ("case", "kwargs"),
    [
        ("nobody measured", {}),
        ("client names no session", {"session_unattributed": True}),
    ],
)
def test_the_remedy_prescribes_reading(case: str, kwargs: dict[str, object]) -> None:
    """Both refusals a caller can act on must name the cheapest sufficient action.

    The ambiguity case is deliberately excluded: its remedy is not "touch a file" at all
    but "finish or close the other checkout", so requiring the word there would force a
    sentence that is false.
    """
    refusal = _refusal_for(**kwargs)
    assert re.search(r"\bREAD(ING)?\b", refusal), (
        f"the {case!r} refusal does not tell the caller to read anything: {refusal}"
    )


@pytest.mark.parametrize(
    ("case", "kwargs"),
    [
        ("nobody measured", {}),
        ("client names no session", {"session_unattributed": True}),
    ],
)
def test_the_remedy_does_not_demand_an_edit(case: str, kwargs: dict[str, object]) -> None:
    """The regression this gate exists for.

    An edit is sufficient and not necessary, and a caller in a read-only checkout has
    only the necessary half. Mentioning edits as an ALTERNATIVE is fine — what must not
    come back is an imperative that leaves reading out.
    """
    refusal = _refusal_for(**kwargs)
    for demand in ("Edit any file", "Editing a file makes", "edit any file"):
        assert demand not in refusal, (
            f"the {case!r} refusal prescribes {demand!r}, which a read-only caller "
            "cannot do — the hook fires on Read, so the remedy must lead with that"
        )


def test_the_check_can_see_a_bad_remedy() -> None:
    """Negative control, answer known before the run.

    Without it, a `_branch_refusal` that returned an empty string would satisfy the
    "does not demand an edit" assertion and fail nothing.
    """
    stale = (
        "Council learns your branch from the `context.sh` hook. "
        "Edit any file in the working tree and it will report it."
    )
    assert not re.search(r"\bREAD(ING)?\b", stale), "the detector cannot see a missing remedy"
    assert "Edit any file" in stale, "the detector cannot see the old imperative"
