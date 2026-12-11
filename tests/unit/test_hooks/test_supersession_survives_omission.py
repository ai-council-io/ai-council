"""A superseded entry says so even when the budget drops its body.

The context hook renders contradictions only for entries whose bodies FIT the delivery
budget. An entry pushed into the omission list therefore arrived as a bare title plus a
`get_knowledge(...)` pointer — an invitation to go and read a retired conclusion, with
nothing on the line saying it was retired.

Measured on a real delivery, 2026-08-23, by session f2: the entry that SUPERSEDES it was
rendered in full twenty lines above the pointer, and nothing connected the two. That is
worse than dropping both — the reader is steered toward the stale half of a pair whose
correct half was already on the page.

This is the project's own rule turned on the newest mechanism in it: a computed signal
must be rendered where it is read. The signal was computed, it reached the payload, and
the one surface that delivers without being asked dropped it.

Verified non-decorative — `{_supersession_note(k)}` removed from the omission line and the
file re-run: **2 failed, 2 passed**. The two that fail are the omitted-entry test and the
both-together test; the two that hold are the controls — an entry nobody retired, and a
retired entry small enough to keep its full warning. Neither control is about the omission
line, which is why neither moves.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_hooks.file_context_route import Channel

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
#:
#: Two instruments were built on 2026-08-23 to answer "which rules are enforced?" and
#: BOTH produced false hits and false misses, in both directions, because a gate and
#: its rule were linked only by a human having read two pieces of English and noticed
#: they agreed. A real gate for `an-empty-result-is-a-fact` was missed by both; a gate
#: covering one instance was credited with a whole class. The true count is unknown.
#:
#: One line, written by the person who already knows why the test exists, removes that
#: dependency. Slugs are the convention FQN tail — the identity the graph uses.
ENFORCES = (
    "a-computed-signal-must-be-rendered-where-it-is-read",
)


HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"


@pytest.fixture(scope="module")
def ctx() -> Channel:
    """The server's renderer (HK-1.2) on the narrow channel: bodies within 8 000, the delivery 9 000."""
    return Channel(8_000, total=9_000)


SUPERSEDED = {
    "fqn": "p::knowledge/note/f410be7c",
    "type": "note",
    "title": "Response-size budgets on convention/knowledge delivery",
    # Big enough that no plausible budget carries it WHOLE. Size alone no longer reaches the
    # name tier — since 2026-09-09 any body can be quoted, so a 40 KB entry on an empty page
    # arrives as a quote. `FILLER` below is what spends the budget and pushes it down.
    "content": "x" * 40_000,
    "matched_by": ["response_budget.py"],
    "contradictions": [{
        "fqn": "p::knowledge/decision/4443063286",
        "title": "Both delivery channels are bounded",
        "direction": "this_is_stale",
        "reason": "bounded the same day",
        "stale_reason": "bounded the same day",
        "source": "declared",
    }],
}

PLAIN = {
    "fqn": "p::knowledge/note/aaaaaaaa",
    "type": "note",
    "title": "Something nobody has retired",
    "content": "y" * 40_000,
    "matched_by": ["response_budget.py"],
    "contradictions": [],
}


def _filler(n: int) -> list[dict]:
    """Entries whose only job is to spend the knowledge budget before the subjects are reached.

    The name tier is now reached by EXHAUSTION, never by an entry's shape or size: `_by_tier`
    quotes candidates in order until the budget runs out and names the rest. So a test about
    the omission line has to put its subject behind enough traffic to be omitted — which is
    also what the live case looks like, a hot file with 125 candidates.
    """
    return [
        {"fqn": f"p::knowledge/note/f{i}", "type": "note", "title": f"filler {i}",
         "content": "f" * 4_000, "matched_by": ["response_budget.py"], "contradictions": []}
        for i in range(n)
    ]


#: Enough to spend a 12 000-character knowledge budget at ~560 per quoted entry, and no more.
#: Swept 14/16/18/20/22 before choosing: at 16 the page reads "14 quoted, 4 named" and both
#: subjects sit in the named four with room to spare. At 30 they overflow past naming into
#: "6 could not be named for space" — a different tier, and the assertions here would then be
#: measuring the wrong one while still looking like a budget test.
FILLER = _filler(16)


def _render(ctx: Channel, entries: list[dict], tmp_path: Path,  # noqa: ARG001
            capsys: pytest.CaptureFixture[str]) -> str:  # noqa: ARG001
    """The whole render, not an internal helper: the defect this file pins lived in the omission loop,
    which no unit of the renderer exposes — a test that reached past the render would have been green
    with the bug in place."""
    return ctx.text({"knowledge": entries, "conventions": [], "smells": [], "findings": []})


def test_an_omitted_superseded_entry_still_says_so(
    ctx: Channel, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    out = _render(ctx, [*FILLER, SUPERSEDED], tmp_path, capsys)

    assert "not shown here" in out, "premise: the body must actually be omitted"
    assert "SUPERSEDED" in out, (
        "the pointer invites a fetch of a retired conclusion and says nothing about it"
    )
    assert "4443063286" in out, "the mark must name the successor, not just warn"


def test_a_plain_omitted_entry_carries_no_warning(
    ctx: Channel, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Positive control. Without it, an implementation that stamped every omission line
    would pass the test above, and the warning would mean nothing within a day."""
    out = _render(ctx, [*FILLER, PLAIN], tmp_path, capsys)

    assert "not shown here" in out
    assert "SUPERSEDED" not in out


def test_both_together_mark_only_the_retired_one(
    ctx: Channel, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The discriminating input: one page, both kinds, one mark."""
    out = _render(ctx, [*FILLER, SUPERSEDED, PLAIN], tmp_path, capsys)

    assert out.count("SUPERSEDED") == 1
    marked = next(
        line for line in out.splitlines() if "SUPERSEDED" in line
    )
    assert "Response-size budgets" in marked, "the mark landed on the wrong entry"


def test_a_superseded_entry_in_the_middle_tier_says_so_too(
    ctx: Channel, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The tier this file did not exist for, and the one the same defect would reopen.

    The middle tier arrived on 2026-09-08 between this file's two cases: an over-budget entry
    was no longer either whole or a bare name but a quote of its opening. Since KC-1.1
    (2026-10-01) that tier shows the entry's title and address instead of the opening — and a
    title alone can state the retired conclusion as plainly as a quote did (the incident's did).

    On the same page, unmarked, that is the 2026-08-23 measurement repeating one tier up. So the
    mark is asserted on all three tiers: whole (the control at the foot of this file), the
    middle tier (here), and named (the three above).

    Mutation: drop `_contradiction_lines` from the titled branch of the renderer -> red here and
    nowhere else, because no other test in this file puts a retired entry in that tier.
    """
    out = _render(ctx, [SUPERSEDED], tmp_path, capsys)

    title_line = next((ln for ln in out.splitlines() if SUPERSEDED["title"] in ln), "")
    assert "not shown here (" in title_line, "control: the subject must be in the middle tier"
    assert "SUPERSEDED ON THIS POINT" in out, (
        "a title stating a retired conclusion reaches the reader unmarked"
    )
    assert "4443063286" in out, "the mark must name the successor, not just warn"


def test_an_entry_that_fits_keeps_the_full_warning(
    ctx: Channel, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Control on the other side: the omission clause must not replace the full one.

    A short superseded entry still gets `_contradiction_lines`, which says WHY and what to
    prefer. The omission clause is a compression of that for the case where nothing else
    fits — not a downgrade of it.
    """
    short = {**SUPERSEDED, "content": "short body"}

    out = _render(ctx, [short], tmp_path, capsys)

    assert "not shown here" not in out
    assert "prefer that entry" in out
    assert "bounded the same day" in out, "the reason survives when there is room for it"
