"""The `n/a` branch NAMES two causes, so a third one is reported as one of them.

`_render_stored` reads the terms through a FILTER — `[t for t in … if isinstance(t, dict)]` —
and then, on an empty list, prints:

    "this body either names no identifiers at all, or names so many equally often
     that no one of them is the term it leans on"

Both of those are statements ABOUT THE BODY. If the payload ever arrives in a shape the filter
drops — objects instead of dicts, a rename upstream, a schema hop that reshaped the rows — the
filter empties the list and the surface asserts one of the two, neither of which was measured.

That is not a blurred tri-state. It is a false statement delivered in the same voice as a true
one, and it is exactly what this project's own rule forbids: a value that could not be computed
says so, and never reports a cause it does not know.

Latent by construction today — nothing upstream sends objects — so the discriminating input
cannot be produced by driving the product. It is supplied here directly, which is the only
place it can be.

Found by session `ai-council-2d` on 2026-09-11 while checking the radius of an unrelated change
(`SubjectTerm` from `NamedTuple` to a frozen dataclass). The type change did NOT cause it; the
filter has always been able to empty a non-empty payload.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import _render_stored

from tests.unit.gateway_double import gateway_double

#: The sentence the `n/a` branch prints. Asserted by its DISTINCTIVE half, not by the whole
#: string: the wording is allowed to change, the claim is not.
_ASSERTS_ABOUT_THE_BODY = "names no identifiers at all"


def _rendered(search_terms: list[Any]) -> str:
    base: dict[str, Any] = {
        "fqn": "knowledge/note/x",
        "linked_count": 0,
        "branches": ["stable"],
        "search_terms": search_terms,
        "title_carries_subject": False,
    }
    client = gateway_double(
        find_similar_knowledge=RuntimeError("no similarity service in a unit test"),
    )
    return asyncio.run(_render_stored(
        client, "p", base,
        title="Subject names avg_lcom", content="body", entry_type="note", patterns=[],
        resolution=AnchorResolution(anchors=[]),
    ))


def test_a_payload_the_filter_could_not_read_is_not_called_an_empty_body() -> None:
    """The discriminating input: rows ARRIVED and none of them survived the filter."""
    out = _rendered([object(), object()])

    assert _ASSERTS_ABOUT_THE_BODY not in out, (
        "two term rows arrived and the filter dropped both, yet the surface still asserts the "
        "BODY names no identifiers — a cause nobody measured, stated in the voice of one that "
        "was. Give the unreadable case its own branch rather than widening the filter."
    )
    assert "could not be read" in out or "unreadable" in out.lower(), (
        "the third case must say what actually happened, not merely fall silent: silence here "
        "is the same ambiguity one level down"
    )


def test_a_genuinely_empty_payload_still_names_its_two_causes() -> None:
    """The negative control, and it is what stops the fix from swallowing the real verdict.

    A body that truly yields no terms must keep the honest two-cause sentence. A repair that
    turned every empty payload into "could not be read" would trade one false statement for
    another, and this assertion is the only thing standing between the two.
    """
    out = _rendered([])

    assert _ASSERTS_ABOUT_THE_BODY in out
    assert "could not be read" not in out


def test_a_readable_payload_is_unaffected() -> None:
    """The second control: the ordinary road must not route through the new branch."""
    out = _rendered([{"term": "avg_lcom", "count": 7, "tied": False, "tie_width": 1}])

    assert "avg_lcom" in out
    assert _ASSERTS_ABOUT_THE_BODY not in out
    assert "could not be read" not in out


# ---------------------------------------------------------------------------
# PARTIAL loss. Found by session `ai-council-2d` on 2026-09-11, against the fix above:
# `terms_unreadable` requires that NOTHING survived, so a mixed payload slips past it —
# and it is both likelier (a type change upstream reaches one conversion path before
# both) and worse, because the surviving rows still render.
# ---------------------------------------------------------------------------

#: The `crowded` sentence, asserted by its distinctive half. It is a claim ABOUT THE BODY.
_ASSERTS_NO_SUBJECT = "leans on none of them"


def _five_tied_terms() -> list[Any]:
    """Five identifiers the body uses equally often — so `tie_width` is 5 for each."""
    return [
        {"term": f"t{i}", "count": 3, "tied": True, "tie_width": 5}
        for i in range(5)
    ]


class _Unreadable:
    """A term row the filter cannot read. Any non-dict does; a class makes the intent plain."""

    term = "t?"
    count = 3


def test_a_partial_loss_does_not_make_the_surface_claim_the_body_has_no_subject() -> None:
    """The claim was PRODUCED BY THE LOSS, and the more was lost the louder it got.

    `widest` is a property of the body (5); `len(raw_terms)` is a property of what survived
    the filter (3). While nothing drops they coincide. The moment something does, the
    comparison's denominator is the failure's own casualty count.
    """
    whole = _rendered(_five_tied_terms())
    assert _ASSERTS_NO_SUBJECT not in whole, (
        "control: with all five rows readable the body does NOT trip the crowded branch, so "
        "any appearance of it below is the loss talking and not the body"
    )

    partial = _rendered(_five_tied_terms()[:3] + [_Unreadable(), _Unreadable()])
    assert _ASSERTS_NO_SUBJECT not in partial, (
        "two rows were unreadable and the surface answered by asserting the BODY leans on no "
        "identifier — a verdict about the entry, manufactured by a failure to read the payload"
    )


def test_a_partial_loss_says_the_list_is_short() -> None:
    """Silence here is the same ambiguity one level down: 3 of 5 with nothing saying so."""
    out = _rendered(_five_tied_terms()[:3] + [_Unreadable(), _Unreadable()])

    assert "2 of 5 term rows could not be read" in out, (
        "the list was truncated from five to three and nothing told the reader"
    )


def test_a_partial_loss_still_shows_the_terms_that_were_readable() -> None:
    """The control against over-repairing: routing partial into the total-loss branch would
    discard three measured, correct terms to avoid a sentence we have already stopped saying."""
    out = _rendered(_five_tied_terms()[:3] + [_Unreadable(), _Unreadable()])

    for term in ("t0", "t1", "t2"):
        assert term in out, f"{term} was readable and must still reach the reader"
    assert _ASSERTS_ABOUT_THE_BODY not in out, (
        "three rows were readable, so this is not the total-loss case"
    )


def test_a_readable_payload_that_is_crowded_still_says_so() -> None:
    """The control that stops the repair from becoming `never say crowded`.

    Without this, suppressing the sentence unconditionally passes every other assertion in
    this file — the same 'repair wider than the defect' that the empty-payload control above
    exists to forbid, one turn later.
    """
    # Six identifiers tied, only three rows sent: the body genuinely has no single subject.
    crowded_payload: list[Any] = [
        {"term": f"c{i}", "count": 2, "tied": True, "tie_width": 6} for i in range(3)
    ]
    out = _rendered(crowded_payload)

    assert _ASSERTS_NO_SUBJECT in out, (
        "nothing was dropped and the tie is genuinely wider than what is shown, so the "
        "measured signal must survive the repair"
    )
    assert "could not be read" not in out


# ---------------------------------------------------------------------------
# The disclosure must reach EVERY verdict that shows the list — not the two that happened
# to carry the `crowded` sentence. Found by driving the renderer across verdicts: the first
# attempt attached the disclosure wherever `crowded` was attached, which is a NEIGHBOURING
# feature, and the `yes` branch shows the list without it. The assertions above could not
# see that, because every one of them drives `title_carries_subject=False`.
#
# Derived from BEHAVIOUR, not from a list of branches: each case names the input that
# selects a verdict, so a branch added later that shows a short list in silence fails here.
# ---------------------------------------------------------------------------


def _one_unreadable_of_two() -> list[Any]:
    return [{"term": "avg_lcom", "count": 7, "tied": False, "tie_width": 1}, _Unreadable()]


@pytest.mark.parametrize(
    ("verdict", "title", "carries"),
    [
        ("yes", "avg_lcom subject", True),
        ("no", "a subject named in prose", False),
        ("n/a", "Заголовок без латиницы", False),
    ],
)
def test_every_verdict_that_shows_the_list_says_when_it_is_short(
    verdict: str, title: str, carries: bool,
) -> None:
    base: dict[str, Any] = {
        "fqn": "knowledge/note/x",
        "linked_count": 0,
        "branches": ["stable"],
        "search_terms": _one_unreadable_of_two(),
        "title_carries_subject": carries,
    }
    client = gateway_double(
        find_similar_knowledge=RuntimeError("no similarity service in a unit test"),
    )
    out = asyncio.run(_render_stored(
        client, "p", base,
        title=title, content="body", entry_type="note", patterns=[],
        resolution=AnchorResolution(anchors=[]),
    ))
    line = next(each for each in out.splitlines() if "search_terms" in each)

    # WHAT EACH OF THE NEXT TWO ASSERTIONS ESTABLISHES, because they are not the same thing
    # and reading them as one is how the second gets deleted as redundant.
    #
    # A verdict is NOT a branch id. Measured 2026-09-11 on the renderer: `yes` and `no` are
    # printed by one branch each, `n/a` by THREE (payload wholly unreadable, honestly empty,
    # title not judgeable). So for `n/a` the verdict narrows the set to three and no further —
    # what pins it to the one that SHOWS a list is the `avg_lcom` assertion below, because the
    # other two `n/a` branches render no list at all and fail there.
    #
    # Named by session `ai-council-2d`, who checked the wording against the branch count
    # rather than against the intent.
    assert f'carried_by_title="{verdict}"' in line, (
        f"this case was written to reach the {verdict!r} verdict and reached something else, "
        f"so whatever it is checking is not what it says: {line[:150]}"
    )
    assert "avg_lcom" in line, (
        "the readable row must still reach the reader — and for the `n/a` case this assertion "
        "is ALSO what selects the branch, since the other two `n/a` branches show no list"
    )
    assert "1 of 2 term rows could not be read" in line, (
        f"the {verdict!r} branch showed a list one row short and said nothing"
    )
