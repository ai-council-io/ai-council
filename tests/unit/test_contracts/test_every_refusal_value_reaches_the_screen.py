"""Every reason a review can refuse to start has a decision on the screen (ADR-146).

`ReviewRunHandle.not_started` travels to the browser by NAME
(`api_gateway/routes/review.py::_not_started`). The Review page reads it for one
thing only: whether it can OFFER something for this refusal — start the branch's
analysis, re-read the branches — or whether the service's own sentence is the
whole answer. That decision lives in ONE table, `REFUSAL_REMEDY` in
`ui/src/features/review/api/use-review-run.ts`, keyed by every member.

## Why every member, including the ones that get no action

A refusal the page has no entry for still renders correctly: the sentence is the
service's, and it names who repairs it. So a missing key is not a broken screen —
it is a decision nobody made. A member added to the proto tomorrow (say, "the
line is being analysed right now") may well deserve an action, and the only
moment anyone will think about that is the moment this gate goes red. `null` is
an answer; silence is not. That is `correctness-must-not-depend-on-a-hand-
maintained-registry`, option 2: the table stays, and forgetting it is impossible.

Derived from the PROTO, never from a list here — a list in this file would be
written by the same person who forgot the TypeScript, and would forget the same
member. And from the proto's TEXT rather than the generated stub, for the reason
the run-state gate beside this one gives: a stub nobody regenerated would turn
this green on exactly the tree where the answer matters.

## What this gate does NOT do

It does not check that an action WORKS — the component tests drive the button
through the real hook against a mocked client, and the smoke leg drives the
refusal against a live stand. It checks that each value has been decided, that
the page decides nothing about values the wire cannot carry, and that the
renderer consults the table rather than a second copy of it.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_PROTO = _ROOT / "proto" / "ai_council" / "review" / "v1" / "review.proto"
_HOOK = _ROOT / "ui" / "src" / "features" / "review" / "api" / "use-review-run.ts"
_CONTROL = _ROOT / "ui" / "src" / "features" / "review" / "components" / "RunReviewControl.tsx"

#: proto3's zero — what an unset field holds, and what a handle carries when a
#: run WAS started. Giving it an entry would give a started run a remedy.
_UNSET = "REVIEW_NOT_STARTED_UNSPECIFIED"
_PREFIX = "REVIEW_NOT_STARTED_"


def _proto_values() -> set[str]:
    """The names the wire can carry, read out of the enum that defines them."""
    body = _PROTO.read_text(encoding="utf-8")
    block = re.search(r"enum ReviewNotStarted \{(.*?)\n\}", body, re.DOTALL)
    assert block is not None, "the enum this gate is about is not in the proto"
    members = set(re.findall(rf"^\s*({_PREFIX}\w+)\s*=", block.group(1), re.M))
    # Five today. The floor is what it takes to be sure the regex matched at all:
    # an empty set would satisfy every assertion below without reading anything.
    assert len(members) >= 4, members
    assert _UNSET in members, "the zero member moved; this gate's exclusion is stale"
    return {m.removeprefix(_PREFIX) for m in members - {_UNSET}}


def _table() -> dict[str, str]:
    """`REFUSAL_REMEDY`'s keys and values, read by line shape.

    The floor sits here rather than at each caller: the regex is exact about a
    line's shape, so a reformat (double quotes, a trailing type assertion) would
    empty the table — and an empty table satisfies "invents nothing" and "does
    not name UNSPECIFIED" vacuously.
    """
    body = _HOOK.read_text(encoding="utf-8")
    block = re.search(
        r"^export const REFUSAL_REMEDY\b[^=]*= \{\n(.*?)^\}", body, re.DOTALL | re.M,
    )
    assert block is not None, f"REFUSAL_REMEDY is not declared in {_HOOK.relative_to(_ROOT)}"
    entries = dict(re.findall(r"^\s+([A-Z_]+): (null|'[\w-]+'),$", block.group(1), re.M))
    assert len(entries) >= 3, (
        f"this gate reads REFUSAL_REMEDY by line shape and found {entries} — if "
        f"the shape moved, every assertion built on it is vacuous"
    )
    return entries


def test_every_refusal_the_wire_can_carry_has_a_decision_on_the_screen() -> None:
    """DERIVED from the proto: a member added there must be decided here."""
    undecided = _proto_values() - set(_table())
    assert not undecided, (
        f"these refusals can reach the Review page and nobody decided what it "
        f"offers for them: {sorted(undecided)}. Give each an entry in "
        f"REFUSAL_REMEDY ({_HOOK.relative_to(_ROOT)}) — `null` when the service's "
        f"sentence is the whole answer."
    )


def test_the_screen_decides_nothing_about_a_refusal_the_wire_cannot_carry() -> None:
    """The other direction: an entry for a value that never arrives is an action
    that can never be offered, and it reads as coverage."""
    invented = set(_table()) - _proto_values()
    assert not invented, f"REFUSAL_REMEDY names refusals the wire cannot carry: {sorted(invented)}"


def test_the_unset_value_has_no_entry() -> None:
    """A started run carries UNSPECIFIED; an entry for it would put a remedy
    beside a run that is going."""
    assert "UNSPECIFIED" not in _table()


def test_the_page_offers_something_for_a_line_nobody_analysed() -> None:
    """The one entry this whole change exists for (ADR-146).

    Asserted by VALUE, not merely by key: `LINE_NOT_ANALYSED: null` passes every
    check above and puts the first review of a new branch back where it was —
    a sentence telling the reader to go somewhere else and press something.
    """
    assert _table().get("LINE_NOT_ANALYSED") not in (None, "null")


def test_the_page_sends_a_reviewer_nobody_offers_to_the_setting() -> None:
    """ADR-165: the project chose a model or a language that is no longer offered.

    Only choosing another repairs it, and nothing on the Review page can: `null`
    here would leave the reader a sentence naming a settings section and no way
    to it, and a pass remedy would spend a branch pass on a problem it cannot touch.
    """
    assert _table().get("SETTINGS_UNUSABLE") == "'choose-reviewer'"


def test_the_renderer_consults_the_table() -> None:
    """A table nobody reads is a list of intentions.

    Asserted structurally on the component that renders a refusal, not on the
    file: `RunReviewControl.tsx` holds more than one function, and the lesson the
    run-state gate recorded three times over is that an instrument whose scope is
    wider than its subject points at green.
    """
    control = _CONTROL.read_text(encoding="utf-8")
    start = control.index("function LineRunStatus")
    body = control[start:control.index("\n}\n", start)]
    assert "REFUSAL_REMEDY[" in body, (
        "LineRunStatus renders refusals without consulting REFUSAL_REMEDY — a "
        "second decision about the same value is how the two drift apart"
    )
