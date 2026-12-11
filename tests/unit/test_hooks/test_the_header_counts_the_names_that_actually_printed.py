"""The header states how the delivery was split. On a full delivery it states a lie.

Found 2026-09-08 while adjudicating a peer session's report. Their example line was not
producible by this renderer -- `_by_tier` initialises every entry to the name tier, so
`whole + quoted + named` always equals what arrived and no entry can be dropped there.
Their DIAGNOSIS was right anyway, and it points at a different line than the one they
quoted. Driving the real renderer with 120 candidates, 60 delivered:

    Knowledge: 120 entries apply here - 2 in full, 0 quoted, 58 named below. 60 more
    matched and were not sent to this hook - ...
    ...
    [Knowledge] 40 further entries apply here and are not named - this delivery is at
    its size limit.
    --- name lines actually printed --- 18

Fifty-eight named below, eighteen below. The two numbers disagree because the header is
appended at the point the tiers are decided, and the names are priced ~100 lines later by
`_omissions_that_fit`, which drops whatever the channel cannot afford. Nothing here is
false in isolation: the total closes across the two lines, and the tail states the
residual. But the header's own sentence is a claim about what follows it, and a reader who
believes it stops looking for the other forty.

That is this module's own stated standard, from the comment above the header:

    "Printing the larger number beside a split that sums to the smaller one leaves the
     reader to subtract, and a remainder nobody names is exactly the omission this line
     was added to end."

WHAT TURNS THESE RED, run 2026-09-08 before trusting them: in `main`, change
`parts.insert(knowledge_header_at, knowledge_header(unnamed))` to `knowledge_header(0)`.
That is the header stating its TIER count rather than the count that survived pricing, and
it renders the line this change replaced byte for byte. Both tests below failed on it
(`the header says 32 named below and 5 are below`) and the control below stayed green.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.test_hooks.file_context_route import Channel

HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"

#: The header's split clause. Kept as one expression so a reformat of the sentence fails
#: here rather than silently matching nothing and passing. Two forms since KC-1.1 (2026-10-01):
#: the middle tier is named by title and address, so it counts among the names.
SPLIT = re.compile(
    r"(\d+) entries apply here — (\d+) in full, (\d+) named below\.",
)

#: A name line, which is the only knowledge line carrying its own size and fetch call.
NAME_LINE = re.compile(r"^ {2}\[Knowledge/\w+\].*— not shown here \(\d+ KB\)", re.M)

#: Every knowledge entry's own line, whatever form it reached. A name carries its marker on
#: that line; a whole entry has no marker of its own, which is why whole is counted by
#: subtraction below rather than matched directly.
ENTRY_LINE = re.compile(r"^ {2}\[Knowledge/\w+\] ", re.M)

#: The drop clause, present only when a name was priced out.
DROP_CLAUSE = re.compile(r"(\d+) could not be named for space")


def _tiers_actually_printed(out: str) -> tuple[int, int]:
    """Count what the render EMITTED, per form, with no reference to the input.

    Whole is the residual because it has no marker of its own: a whole entry is a header
    line followed by its indented body, and a body line is not distinguishable from any
    other indented text by shape alone. A name carries a marker nothing else emits — on its
    first line, the middle tier's titled entries included — so subtracting the names from the
    entry lines leaves whole exactly.
    """
    named = len(NAME_LINE.findall(out))
    whole = len(ENTRY_LINE.findall(out)) - named
    return whole, named


def _load(monkeypatch: pytest.MonkeyPatch, budget: str) -> Channel:  # noqa: ARG001
    """The server's renderer (HK-1.2) on a channel whose ceiling is also the whole render's: this
    test is about the total — the bound the names are priced against."""
    return Channel(int(budget))


def _entries(n: int, body: int, candidates: int) -> list[dict]:
    return [
        {
            "type": "decision",
            "title": f"entry number {i} with a title of a realistic length",
            "content": "\n".join([f"first line of entry {i}", "second line", "z" * body]),
            "fqn": f"p::knowledge/decision/n{i}",
            "matched_by": [f"anchor{i}.py"],
            "candidates": candidates,
        }
        for i in range(n)
    ]


def _render(module: Channel, capsys: pytest.CaptureFixture[str],  # noqa: ARG001
            tmp_path: Path, payload: dict) -> str:  # noqa: ARG001
    return module.text(payload)


def test_named_below_is_the_number_of_names_below(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The live reproduction: 60 entries reaching the hook out of 120 that matched.

    The payload is chosen so the names DO overflow -- with no overflow the broken version
    and the fixed one print the same header, which is the decorative check this project
    forbids. The control below is that same payload with room to spare.
    """
    context = _load(monkeypatch, "9000")

    out = _render(context, capsys, tmp_path, {"knowledge": _entries(60, 2_000, 120)})

    split = SPLIT.search(out)
    assert split, f"the header's split clause did not render at all:\n{out[:600]}"
    claimed = int(split.group(3))
    printed = len(NAME_LINE.findall(out))
    assert printed, "no name line rendered, so this payload cannot discriminate"
    assert claimed == printed, (
        f"the header says {claimed} named below and {printed} are below. "
        f"A reader who believes the header stops looking for the other "
        f"{claimed - printed}."
    )


def test_the_header_names_every_entry_it_did_not_show(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The split has to close against the total, or the reader is left subtracting.

    Same payload, and the arithmetic is the point: whole + named + whatever the channel could
    not name + whatever never reached this hook must equal the total the header opens with.
    """
    context = _load(monkeypatch, "9000")

    out = _render(context, capsys, tmp_path, {"knowledge": _entries(60, 2_000, 120)})

    split = SPLIT.search(out)
    assert split
    total, whole, named = (int(g) for g in split.groups())
    unsent = int(m.group(1)) if (m := re.search(r"(\d+) more matched and were not sent", out)) else 0
    dropped = int(m.group(1)) if (m := re.search(r"(\d+) could not be named for space", out)) else 0

    assert dropped, (
        "this payload was supposed to overflow the name section; it did not, so the "
        "check cannot tell the broken version from the fixed one"
    )
    assert whole + named + dropped + unsent == total, (
        f"{whole} + {named} + {dropped} + {unsent} != {total}; the header "
        f"leaves {total - (whole + named + dropped + unsent)} entries unaccounted for"
    )


def test_a_delivery_that_fits_says_nothing_about_names_it_did_not_drop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The control, and the direction the fix must not move.

    With room to spare there is no drop, so the header must carry no drop clause -- a
    clause reading `0 could not be named for space` on every delivery costs every reader
    and tells none of them anything.
    """
    context = _load(monkeypatch, "180000")

    out = _render(context, capsys, tmp_path, {"knowledge": _entries(6, 200, 6)})

    assert "could not be named for space" not in out
    split = SPLIT.search(out)
    assert split
    total, whole, named = (int(g) for g in split.groups())
    assert whole + named == total == 6


@pytest.mark.parametrize(
    "budget",
    # Chosen to walk the whole shape of the render rather than to sample it: at 8 000 the
    # names are crushed to a handful, by 13 500 nearly all of them fit, and the crossings
    # in between are where the header's arithmetic changes. 12 247 is in the list because
    # it was the tightest point measured on this payload — 12 243 characters rendered
    # against a 12 247 budget, four to spare — and a claim about fitting is worth most
    # where there is almost no room.
    [8_000, 9_233, 10_192, 11_151, 12_110, 12_247, 12_795, 13_069, 13_891],
)
def test_every_number_in_the_header_is_counted_from_what_was_emitted(
    budget: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """All four numbers, against the section itself — the general form of the fix above.

    Raised by a peer session (`ai-council-4f`) reviewing that fix: the defect was a header
    computed from INTENT while the section was produced later, and a check that the five
    numbers SUM to the total passes whenever two errors are equal and opposite. That is
    the same shape one level up. So nothing here is compared against the input: `whole` and
    `named` are counted out of the rendered text, and the delivery must also fit the channel
    it just described.

    `whole` and the middle tier's titled names are structurally safe today — their loops
    append unconditionally, so neither count can exceed what prints. That is exactly why they
    are asserted: the tier work this file belongs to adds pricing inside those loops, and the
    day one of them can skip an entry, the header goes back to describing a section it was
    written before, silently and in this same shape.

    WHAT IT DOES NOT CATCH, measured rather than assumed. The shrink loop in
    `_omissions_that_fit` re-prices the header on every pop
    (`header_cost(unnamed + 1) - header_cost(unnamed)`), which is worth at most one
    character per digit boundary the count crosses — two over any plausible range. Deleting
    that line and re-running this sweep changes nothing at any of the nine budgets, because
    the loop stops as soon as it fits and popping a name frees ~150 characters against a
    1-character error. It is kept because it is correct, not because this proves it.

    The ENTRY re-pricing one line above it (`header_cost(unnamed) - header_cost(0)`, the
    whole ~35-character drop clause) is a different matter and IS load-bearing: deleting
    that overflowed the budget at 10 of 44 swept budgets, by 1 to 32 characters, with the
    header's own numbers still agreeing with the section. That is what the last assertion
    here is for, and it is the only one of the two that has been seen to fail.
    """
    context = _load(monkeypatch, str(budget))

    out = _render(context, capsys, tmp_path, {"knowledge": _entries(60, 2_000, 120)})

    split = SPLIT.search(out)
    assert split, f"the header's split clause did not render at all:\n{out[:600]}"
    total, whole, named = (int(g) for g in split.groups())
    p_whole, p_named = _tiers_actually_printed(out)

    assert (whole, named) == (p_whole, p_named), (
        f"at budget {budget} the header claims {whole} in full / {named} named, and the "
        f"section below it holds {p_whole} / {p_named}. A reader who believes the header "
        f"stops looking for the difference."
    )
    assert len(out) <= budget, (
        f"the delivery is {len(out)} characters against a {budget} budget — it overflowed "
        f"the channel while stating how it had been fitted into it. Past the cliff the "
        f"client discards the WHOLE payload, so the accounting line goes too."
    )


def test_the_sweep_payload_actually_stresses_the_pricing() -> None:
    """The control on the sweep above, because a payload that fits proves nothing.

    If the bodies ever stop overflowing, every assertion up there passes over a delivery
    that had nothing to drop — green, and measuring the pricing not at all.
    """
    entries = _entries(60, 2_000, 120)
    assert sum(len(e["content"]) for e in entries) > 13_891 * 2, (
        "the payload no longer exceeds the largest swept budget, so the names cannot be "
        "priced out and the sweep has stopped discriminating"
    )
