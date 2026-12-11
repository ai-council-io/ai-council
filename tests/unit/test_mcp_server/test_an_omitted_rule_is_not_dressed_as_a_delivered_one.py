"""A rule that did not fit may be named; it may not wear a delivered rule's markings.

## The hole this closes, beside the one already closed

`never-truncate-convention-text-when-delivering-it` forbids clipping the body of a rule
that IS shown, and `_fmt_check` obeys it: a convention is emitted whole or not at all,
and `test_response_fits_and_omissions_are_named` pins that. Nothing governed the
STAND-IN for the rule that was left out — and clause 2 of
`a-convention-arrives-whole-or-is-not-made-to-look-like-one` is about exactly that:

    A stand-in must not carry the rule's markings. No severity token, no line shape
    shared with a delivered rule. If a reader must compare indentation or scroll to a
    header to tell a rule from a name, the surface has already failed.

Before this test, `_fmt_check` emitted a delivered per-path rule as

    <convention severity="must" name="X">…the whole body…</convention>

and an omitted one as

    <convention severity="must" name="Y">full text not included — fetch with …</convention>

Same tag, same attributes, in one document. The two are told apart only by reading the
element's text — which is the comparison the rule says a reader must not have to make.
Measured on this project 2026-08-25, four sessions asked to check themselves had each
cited a rule they had never read; one found on reading it that its case was not covered
at all.

## Why the names stay here, when the push channel dropped its own

The rules render of the prompt hooks (`mcp_server/hook_delivery/project_rules.py`) prints a
COUNT and no names, and that is right for a channel nobody asked for: measured there, the names
alone cost 5 345 of an 8 000-character budget while one body arrived per turn. This surface is
the opposite case — the agent CALLED `check_conventions_before_editing`, and a name here is one `list_conventions`
away, in the same turn, by the same hand. Clause 4 weighs the name against what its
characters cost; on a pull tool the name is usable, so it is kept and made
unmistakable instead of dropped.

The MUST count is kept as an aggregate on the parent, which is the one thing the
severity attribute was carrying that a reader can act on: how much of what is missing
is not optional.
"""

from __future__ import annotations

import re

from mcp_server.tools.enforcement import _fmt_check

#: Tags the formatter uses for a rule it DELIVERED WHOLE. Read off the formatter's own
#: output below rather than trusted from here — this list only says where to look.
_DELIVERED_TAGS = ("project_convention", "convention")


def _conv(name: str, size: int, severity: str = "must") -> dict:
    return {"name": name, "severity": severity, "description": "y" * size}


def _response_with_both() -> str:
    """One document carrying a delivered rule AND a block of omitted ones.

    Both halves in ONE response on purpose: the defect is a COLLISION, and a test that
    rendered them separately would find two well-formed documents and no collision.
    """
    return _fmt_check({
        "project_conventions": [_conv(f"rule-{i}", 9_000) for i in range(20)],
        "results": [{
            "path": "a.py",
            "conventions": [_conv("delivered-path-rule", 40, severity="should")],
        }],
    })


class TestAStandInIsNotShapedLikeARule:
    def test_the_delivered_tag_is_never_reused_for_a_name(self) -> None:
        out = _response_with_both()
        assert "<omitted" in out, "fixture must actually overflow the budget"

        block = out.split("<omitted", 1)[1].split("</omitted>", 1)[0]
        for tag in _DELIVERED_TAGS:
            assert f"<{tag} " not in block, (
                f"an omitted rule is announced with <{tag}>, the same element a "
                f"delivered rule uses — a reader parsing this document cannot tell a "
                f"rule from a name"
            )

    def test_a_name_carries_no_severity_token(self) -> None:
        """The marking that does the damage.

        `severity="must"` beside a name is the rule's own authority attached to text
        that is not the rule. It reads as a MUST the reader has seen.
        """
        out = _response_with_both()
        block = out.split("<omitted", 1)[1].split("</omitted>", 1)[0]
        assert 'severity="' not in block, (
            "a stand-in carries a severity token, so it wears the authority of a rule "
            "whose body the reader has not been given"
        )

    def test_it_says_what_it_is_beside_what_it_is_not(self) -> None:
        """Clause 3: adjacent, not in a header met fifty lines earlier."""
        out = _response_with_both()
        header = out.split("<omitted", 1)[1].split(">", 1)[0]
        assert "not the rule" in header.lower() or "names only" in header.lower(), (
            "the disclaimer must sit on the block itself, where the reader meets the "
            f"names — got: {header!r}"
        )

    def test_how_many_of_the_missing_are_not_optional(self) -> None:
        """What the per-name severity was worth, kept in the only form that cannot be
        mistaken for a rule: a number about the population."""
        out = _response_with_both()
        header = out.split("<omitted", 1)[1].split(">", 1)[0]
        match = re.search(r'must_count="(\d+)"', header)
        assert match, f"the count of undelivered MUSTs is gone entirely — got {header!r}"
        omitted = re.search(r'count="(\d+)"', header)
        assert omitted
        assert int(match.group(1)) == int(omitted.group(1)), (
            "every rule in this fixture is a MUST, so the two counts must agree; a "
            "must_count that cannot move is not a measurement"
        )

    def test_a_note_does_not_inflate_the_must_count(self) -> None:
        """The control for the assertion above. Without it, `must_count = count` would
        satisfy every test here while measuring nothing."""
        out = _fmt_check({
            "project_conventions": [
                *[_conv(f"must-{i}", 9_000) for i in range(19)],
                _conv("just-a-note", 9_000, severity="note"),
            ],
            "results": [],
        })
        header = out.split("<omitted", 1)[1].split(">", 1)[0]
        omitted = int(re.search(r'count="(\d+)"', header).group(1))  # type: ignore[union-attr]
        musts = int(re.search(r'must_count="(\d+)"', header).group(1))  # type: ignore[union-attr]
        assert musts < omitted, (
            "a `note` was counted as a MUST, so the number a reader would act on is "
            f"wrong: {musts} of {omitted}"
        )


class TestTheNameIsStillUsable:
    """The stand-in is allowed to exist only because the reader can act on it. These
    pin what must survive the reshaping — otherwise the fix for a misleading line is a
    line that helps nobody."""

    def test_the_name_and_the_way_to_fetch_it_are_both_there(self) -> None:
        out = _response_with_both()
        block = out.split("<omitted", 1)[1].split("</omitted>", 1)[0]
        assert 'name="rule-19"' in block
        assert 'list_conventions(name_match="rule-19")' in block

    def test_a_rule_that_was_delivered_never_lands_in_the_block(self) -> None:
        out = _response_with_both()
        block = out.split("<omitted", 1)[1].split("</omitted>", 1)[0]
        assert "delivered-path-rule" not in block
        assert "y" * 9_000 not in block, "a stand-in must carry no body at all"
