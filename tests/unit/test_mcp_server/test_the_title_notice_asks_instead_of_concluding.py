"""The title line may state what it saw. It may not state what that means.

`correction_placement` warns an author that a correction landed past the embedding window. One of
its lines is about the TITLE, and it used to read *"the TITLE still asserts X, **which this
correction takes back**"*.

What the producer observes is exact and narrower:

    the title asserts X
    the CHANGED REGION of this edit also carries X
    X did not enter the title in this same edit

Between that and "the correction takes X back" is one step nothing in the mechanism can take —
**rewriting a statement is not withdrawing it.** Session f2 measured their own case: they retyped
sentences carrying `976`, `1018` and `260` while correcting something else, and were told to strip
those tokens from the title. Those tokens are the only terms the entry is found by, so following
the advice would have made it unreachable in order to remove a claim it was still making.

The step cannot be guarded by a size rule either. f2 measured three shapes — 7 %, 94 % and 100 % of
the body rewritten — and the trigger depended solely on whether the text carrying the token fell in
the changed region, never on the write path and never on the fraction. There is no threshold; the
repair is grammatical.

Why a question rather than silence: this mechanism's founding trade is recorded in
`knowledge/decision/a7ee74c9682e46acb61b858bc0aeb839` — *a plausible wrong line costs trust in every
line after it; a missed one costs a single unflagged entry* — and it settled toward silence twice.
A false DIRECTIVE spends that trust. A question costs a second to dismiss, and on the two real hits
of the mechanism's first hour it does the same work the assertion did.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.correction_placement import CorrectionPlacement
from mcp_server.tools.knowledge_tool import _correction_placement_notice

#: f2's real shape: numbers carried in the title, retyped by an edit that withdrew something else.
_RETYPED = {
    "correction_placement": {
        "at": 4284,
        "indexed_through": 242,
        "markers": ["поправка"],
        "title_tokens_in_changed_region": ["976", "1018", "260"],
    },
}


def _rendered(payload: dict[str, Any]) -> str:
    return "\n".join(_correction_placement_notice(payload))


def test_the_producer_names_what_it_saw_rather_than_what_it_would_mean() -> None:
    """The field name is half the defect, and the earlier one carried the conclusion inside it.

    `title_at_risk` presumes the risk; a renderer written from that name states it. The
    docstring of the producer recorded the promotion in its own words — *"f2 proposed asking;
    the tokens make it a fact to state"* — so the name is where a question became an assertion.

    Asserted against the NamedTuple's own fields rather than a list of expected names: the producer defines
    the contract, and a test restating the contract is written by whoever forgot it.
    """
    fields = set(CorrectionPlacement._fields)  # noqa: SLF001

    assert "title_tokens_in_changed_region" in fields
    assert "title_at_risk" not in fields, (
        "the field name asserts a verdict the producer cannot reach — it observes token overlap "
        "with the changed region, not withdrawal"
    )


def test_the_line_states_the_overlap_and_asks_about_the_meaning() -> None:
    rendered = _rendered(_RETYPED)

    assert "`976`" in rendered, "the observation is worth reporting and stays"
    assert "rewrote text carrying" in rendered, (
        "what the mechanism actually saw has to be in the sentence, or the reader cannot judge "
        "the question it is being asked"
    )
    assert "IF your correction withdraws" in rendered, "the meaning is offered as a condition"
    assert "rewriting a statement is not withdrawing it" in rendered, (
        "the reader needs the reason the question is a question — without it a conditional reads "
        "as a softened directive and is followed anyway"
    )


def test_it_never_tells_the_author_the_correction_took_the_title_back() -> None:
    """The exact sentence that produced the harmful advice, pinned as forbidden.

    Named rather than described: this is one specific claim the mechanism cannot support, and a
    test that checks for its absence is the only form that survives someone re-adding it in a
    rephrasing. The two positive assertions above cover the shape; this covers the relapse.
    """
    rendered = _rendered(_RETYPED)

    assert "takes back" not in rendered, (
        "the notice asserts that the correction withdrew the title's claim — it observed token "
        "overlap and cannot know that; f2 measured the case where it is false"
    )
    assert "no longer makes" not in rendered, (
        "same claim in the other wording — the entry 'advertising a claim it no longer makes' "
        "states the withdrawal as settled"
    )


def test_nothing_is_said_when_no_title_token_was_rewritten() -> None:
    """The input on which a renderer that always speaks answers wrongly.

    Also the common case by a wide margin: most corrections touch no text carrying a title's
    numbers, and a line printed on every one of them is the noise the founding trade refuses.
    """
    quiet = {
        "correction_placement": {
            "at": 4284, "indexed_through": 242,
            "markers": ["поправка"], "title_tokens_in_changed_region": [],
        },
    }

    rendered = _rendered(quiet)

    assert rendered, "the placement notice itself still fires — only the title line is silent"
    assert "TITLE" not in rendered
