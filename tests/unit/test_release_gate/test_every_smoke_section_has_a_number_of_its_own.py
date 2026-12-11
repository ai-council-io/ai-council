"""No two smoke sections may print the same number.

When the gate goes red, a person reads the number and opens that leg. A number
shared by two sections sends them to the wrong one — and this has now happened
twice, which is what makes it a gate rather than a fixed typo:

    2026-09-02  `--- 16h. Review: …` took the number the knowledge-search leg had
                printed since 2026-08-27. Resolved by leaving that leg with NO
                number of its own (`browser-knowledge-search-leg.sh`, header).
    2026-09-09  `--- 16k. MCP: a real client names its own session` and
                `--- 16k. Knowledge: an entry that was written can be read back`
                printed the same number in both runs of the same afternoon.

The numbers are a registry kept by hand, spread across `e2e-smoke.sh` and six leg
files, and nothing connects an author adding a leg to the numbers already taken.
That is exactly the shape `Correctness must not depend on a hand-maintained
registry` forbids, and its option 1 (move the guarantee into the code that creates
the instance) is unavailable here: a heading is a literal in a shell script, there
is no creating code to attach anything to. So it gets option 2 — a test that
derives the true set and fails on divergence.

## What it does not do

It does not check that the numbers are in printing ORDER, and they are not: the
smoke prints 16g, 16c, 16f, 16l, 16h in that sequence. Ordering them is a
different decision — the letters record when a leg was written, not when it runs —
and pinning it here would freeze an order nobody has chosen. Uniqueness is the
property a reader actually depends on.

It also says nothing about a leg that prints no heading at all
(`browser-knowledge-search-leg.sh` deliberately prints none, running inside 16g).
An absent number cannot collide, and requiring one would undo the 2026-09-02 fix.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
INTERNAL = REPO / "scripts" / "internal"

#: A printed section label, in EITHER shape the smoke uses:
#:
#:     echo "--- 16k. MCP: … ---"          the framed heading
#:     echo "  16h. Commit timeline: …"    a leg labelling itself, no frame
#:
#: The first version of this gate matched only the framed shape and therefore could
#: not see `commit-timeline-leg.sh:36` — which printed `16h`, the number the review
#: section already had. The gate's own docstring claimed no two sections share a
#: number while two did, and it was found by reading a live run's output rather than
#: by the gate. A sweep that derives its population by ONE shape is blind to every
#: instance written in another, and its silence reads exactly like health.
#:
#: The letters are `[a-z]*`, not `[a-z]?`. Once the single letters ran out the smoke went on to
#: `16za` (2026-09-23) and `16zb`, and a one-letter pattern cannot match `16za.` at all: the label
#: fell out of the population without a sound, and a second `16za` would have passed this gate.
#: The same shape as the frame above — a population derived by one spelling is blind to the next.
_HEADING = re.compile(
    r'echo\s+"\s*(?:---\s+)?(?P<label>[0-9]+[a-z]*)\.\s+(?P<text>.+?)(?:\s+---)?"',
)

#: A known-answer row, in the sense the project's own rule asks for: this section
#: has existed since the smoke did. If the sweep stops finding it, the sweep is
#: broken — a uniqueness check over an empty set passes for the wrong reason.
_MUST_BE_FOUND = "16"


def _headings() -> list[tuple[str, str, str]]:
    """Every (label, text, file) the smoke and its legs print."""
    found: list[tuple[str, str, str]] = []
    for script in sorted(INTERNAL.glob("*.sh")):
        for match in _HEADING.finditer(script.read_text()):
            found.append((match["label"], match["text"], script.name))
    return found


class TestTheSweepItselfWorks:
    """A registry gate that finds nothing reports perfect health."""

    def test_it_finds_the_headings_at_all(self) -> None:
        found = _headings()
        assert len(found) >= 8, f"only {len(found)} headings — the sweep is broken"

    def test_it_sees_a_label_printed_without_the_frame(self) -> None:
        """The shape the first version was blind to. Without this the widened regex
        could be narrowed back by anyone tidying it, and the gate would go quiet
        again rather than red."""
        unframed = [
            f"{label}. {text}"
            for label, text, file in _headings()
            if file == "commit-timeline-leg.sh"
        ]
        assert unframed, "the sweep no longer sees an unframed label"

    def test_it_sees_a_label_with_more_than_one_letter(self) -> None:
        """The shape the single-letter pattern was blind to; `16zb` is printed by e2e-smoke.sh
        itself. Narrow the letters back to one and this goes red instead of the gate going quiet."""
        labels = [label for label, _text, _file in _headings()]
        assert "16zb" in labels, labels

    def test_it_finds_the_row_whose_answer_is_known(self) -> None:
        labels = [label for label, _text, _file in _headings()]
        assert _MUST_BE_FOUND in labels, labels


class TestNumbersAreNotShared:
    def test_no_number_is_printed_by_two_sections(self) -> None:
        found = _headings()
        counts = Counter(label for label, _text, _file in found)
        shared = {label: n for label, n in counts.items() if n > 1}
        if shared:
            detail = "\n".join(
                f"  {label}. {text}   ({file})"
                for label, text, file in found
                if label in shared
            )
            msg = (
                "two sections print the same number, so a red gate names a leg "
                f"the reader cannot identify:\n{detail}"
            )
            raise AssertionError(msg)
