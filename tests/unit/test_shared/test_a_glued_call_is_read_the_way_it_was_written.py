"""`split_glued_call` reads a value that swallowed the rest of its call — every shape production holds.

The shapes are production's, read with read-only Cypher and SQL on 2026-09-23 and kept here with
the VALUES replaced (the markup, whitespace and order are verbatim; the words are not a customer's):

    knowledge  </content>\\n                                           18 entries
               </content>\\n</invoke>\\n                              2
               \\n</content>\\n<parameter name="type">…                 1  (d12436960a…)
               </content>\\n<tags>[…]</tags>\\n<affected_patterns>[…]   1  (bare form)
               </content>\\n<affected_patterns>a, b</affected_patterns>\\n</invoke>\\n   1
               \\n</content>\\n<parameter name="tags">[…]                1
               </content>\\n<parameter name="affected_patterns">[…]      1
               </content>\\n<parameter name="tags">[…]\\n\\n\\n\\n## …   1  (a later edit appended below)
               </content>\\n\\n\\n\\n---\\n\\n## …                      2  (a stray close mid-body)
    reports    </could_not>\\n<parameter name="worked_around">…          3
               …</worked_around>\\n<parameter name="would_unblock">…</would_unblock>\\n<parameter name="reported_by">…
               …</worked_around>\\n<parameter name="would_unblock">…</parameter>\\n<parameter name="reported_by">…
               …</would_unblock>\\n<parameter name="subject">…

The controls are production's too: a report QUOTING `<knowledge …>…</knowledge>` in its own words,
and one naming placeholders `<session-dir>/<project>`. Both must come back untouched.
"""
from __future__ import annotations

import pytest
from ai_council_shared.tool_arguments import (
    GluedCall,
    glued_parameter,
    own_closing_tail,
    split_glued_call,
    to_list,
)


def _split(field: str, value: str) -> GluedCall:
    call = split_glued_call(field, value)
    assert call is not None, value
    return call


class TestTheCallsOwnCloseIsATailNotAGlue:
    @pytest.mark.parametrize(
        "value",
        ["body of the entry</content>\n", "body of the entry</content>\n</invoke>\n"],
        ids=["close", "close-then-invoke"],
    )
    def test_a_tail_is_cut_and_is_not_a_glued_call(self, value: str) -> None:
        cut = own_closing_tail("content", value)
        assert cut is not None and value[:cut] == "body of the entry"
        assert split_glued_call("content", value) is None


class TestAParameterWrittenInsideTheValue:
    def test_the_named_form_running_to_the_end(self) -> None:
        call = _split("content", 'the body\n</content>\n<parameter name="type">decision')
        assert call == GluedCall(own="the body", parameters=(("type", "decision"),), rest="")

    def test_the_bare_form_with_closes_and_an_invoke(self) -> None:
        value = (
            'the body</content>\n<tags>["alpha", "beta", "gamma"]</tags>\n'
            '<affected_patterns>["services/one/*", "services/two/*"]</affected_patterns>\n</invoke>\n'
        )
        call = _split("content", value)
        assert call.own == "the body"
        assert call.parameters == (
            ("tags", '["alpha", "beta", "gamma"]'),
            ("affected_patterns", '["services/one/*", "services/two/*"]'),
        )
        assert call.rest == ""

    def test_a_comma_list_in_the_bare_form(self) -> None:
        value = "the body</content>\n<affected_patterns>one_a, one_b, two</affected_patterns>\n</invoke>\n"
        call = _split("content", value)
        assert call.parameters == (("affected_patterns", "one_a, one_b, two"),)
        assert to_list(call.parameters[0][1]) == ["one_a", "one_b", "two"]

    def test_a_list_running_to_the_end(self) -> None:
        call = _split("content", 'the body\n</content>\n<parameter name="tags">["a-1", "b-2"]')
        assert call.parameters == (("tags", '["a-1", "b-2"]'),) and call.rest == ""
        assert to_list(call.parameters[0][1]) == ["a-1", "b-2"]

    def test_text_appended_below_the_markup_is_swallowed_and_does_not_read_as_a_list(self) -> None:
        """A later edit appended below the glued `tags`: the value has no close, so it runs to the
        end — and it then refuses to parse, which is what keeps a repair from guessing a boundary."""
        value = 'the body</content>\n<parameter name="tags">["a", "b"]\n\n\n\n## Update\nlater text'
        (name, raw), = _split("content", value).parameters
        assert name == "tags"
        with pytest.raises(ValueError, match="malformed"):
            to_list(raw)


class TestTheReportShapes:
    def test_one_parameter_to_the_end(self) -> None:
        call = _split("could_not", 'I could not X</could_not>\n<parameter name="worked_around">did Y')
        assert call == GluedCall(own="I could not X", parameters=(("worked_around", "did Y"),), rest="")

    def test_three_parameters_closed_by_their_own_names(self) -> None:
        value = (
            'I could not X</could_not>\n<parameter name="worked_around">did Y</worked_around>\n'
            '<parameter name="would_unblock">a grant</would_unblock>\n'
            '<parameter name="reported_by">the distill job'
        )
        assert _split("could_not", value).parameters == (
            ("worked_around", "did Y"), ("would_unblock", "a grant"), ("reported_by", "the distill job"),
        )

    def test_a_value_without_a_close_ends_where_the_next_named_parameter_begins(self) -> None:
        """Otherwise it would run on to the NEXT parameter's close and carry that parameter inside."""
        value = (
            'I could not X</could_not>\n<parameter name="worked_around">did Y\n'
            '<parameter name="would_unblock">a grant</parameter>'
        )
        assert _split("could_not", value).parameters == (
            ("worked_around", "did Y"), ("would_unblock", "a grant"),
        )

    def test_closed_by_parameter_then_the_next(self) -> None:
        value = (
            'did Y</worked_around>\n<parameter name="would_unblock">a grant</parameter>\n'
            '<parameter name="reported_by">the distill job'
        )
        call = _split("worked_around", value)
        assert call.own == "did Y"
        assert call.parameters == (("would_unblock", "a grant"), ("reported_by", "the distill job"))


class TestWhatIsNotAGluedCall:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("content", "body</content>\n\n\n\n---\n\n## A later section\ntext"),
            ("could_not", 'it answered «<knowledge count="0">No matching entries.</knowledge>» and stopped'),
            ("could_not", "wrote into path/<session-dir>/<project> by hand"),
            ("content", "no markup at all"),
        ],
        ids=["stray-close-mid-body", "quoted-markup", "placeholders", "plain"],
    )
    def test_left_alone(self, field: str, value: str) -> None:
        assert split_glued_call(field, value) is None
        assert own_closing_tail(field, value) is None

    def test_a_value_quoting_its_own_tag_is_a_quotation(self) -> None:
        """The close belongs to the quote that opened it, not to the call."""
        assert split_glued_call("content", "see <content>x</content>\n<tags>[]</tags>") is None


#: A knowledge write's parameters — the siblings the write path knows for `content`.
_SIBLINGS = ("title", "type", "format", "tags", "affected_patterns")


class TestMarkupQuotedAsCodeIsAQuotation:
    """A close inside Markdown code is prose ABOUT the markup, on both paths.

    Found on the local stand, 2026-09-23: the knowledge entry for ADR-135 and a curation changelog
    quote the glued shape in backticks, and both were named by the repair on every start as if a
    call had written them. The write path refused the same text outright — so the very note that
    documents this defect could not have been stored.
    """

    @pytest.mark.parametrize(
        "value",
        [
            "в теле записи лежало `…</content><title>…<tags>…`; дальше проза.",
            "carries trailing text (`</content><tags>...</tags><affected_patterns>...</invoke>`) — the class.",
            "a span with a tick inside: `` `x`</content><tags>[]</tags> `` and on.",
            'Example:\n```\nbody</content>\n<parameter name="tags">["a"]\n```\nThat is what the model wrote.',
            'Example:\n~~~text\nbody</content>\n<tags>["a"]</tags>\n~~~\nThat is what the model wrote.',
        ],
        ids=["inline-adr135", "inline-curation", "double-backtick-span", "fence-backticks", "fence-tildes"],
    )
    def test_neither_path_reads_it_as_a_call(self, value: str) -> None:
        assert glued_parameter("content", value, _SIBLINGS) is None
        assert split_glued_call("content", value) is None

    @pytest.mark.parametrize(
        "value",
        [
            '```\ncode\n```\nthe end.</content>\n<parameter name="tags">["a"]',
            'Use the `make command.</content>\n<parameter name="tags">["a"]',
            'First `open\n\nSecond.</content>\n<parameter name="tags">["a"]</parameter>\n\nlater ` tick',
            'Run `make` first.</content>\n<tags>["a"]</tags>',
            # An UNCLOSED fence is Markdown's code to the end of the text — and it is also what a
            # body looks like when the model forgot the fence and then glued. A quotation by a
            # careful author closes its fence; a glued call is the failure this reader exists for.
            'Example:\n```\nthe body.</content>\n<parameter name="tags">["a"]',
        ],
        ids=["after-a-closed-fence", "unmatched-backtick", "ticks-in-two-paragraphs", "span-closed-before",
             "unclosed-fence"],
    )
    def test_a_real_glue_beside_code_is_still_read(self, value: str) -> None:
        found = glued_parameter("content", value, _SIBLINGS)
        assert found is not None and found[0] == "tags", found
        assert _split("content", value).parameters == (("tags", '["a"]'),)

    def test_a_quotation_before_the_real_glue_is_skipped_not_taken(self) -> None:
        value = 'Quote: `</content><tags>x</tags>` done.\nbody end.</content>\n<parameter name="tags">["a"]'
        found = glued_parameter("content", value, _SIBLINGS)
        assert found == ("tags", value.index("</content>", value.index("body end")))
        call = _split("content", value)
        assert call.own == "Quote: `</content><tags>x</tags>` done.\nbody end."
        assert call.parameters == (("tags", '["a"]'),)


class TestTextAfterTheParametersIsReported:
    def test_words_after_a_closed_parameter_are_the_rest(self) -> None:
        value = 'the body</content>\n<parameter name="tags">["a"]</parameter>\nand then some words'
        call = _split("content", value)
        assert call.parameters == (("tags", '["a"]'),)
        assert call.rest == "and then some words"
        # One newline is not a paragraph break: the words continue the markup's own block.
        assert call.rest_after_blank_line is False


class TestALaterParagraphBelowTheMarkup:
    """Whether the text after the markup starts a paragraph of its own — the one fact that tells an
    edit appended later from words that continue the markup. `update_knowledge` joins an append to
    the stored body with a blank line whatever the body ended with (`_compose_append`), so an
    appended paragraph always has one in front of it; a quotation in prose runs on without one."""

    @pytest.mark.parametrize(
        ("value", "blank"),
        [
            ('the body</content>\n<parameter name="tags">["a"]</parameter>\n\nA later paragraph', True),
            ('the body</content>\n<parameter name="tags">["a"]</parameter>\n</invoke>\n\n## Update', True),
            # The blank line must be the one IN FRONT of the words: appends are joined at the very
            # end of the stored body, so a blank line further up says nothing about them.
            ('the body</content>\n<parameter name="tags">["a"]</parameter>\n\n</invoke>\nwords', False),
            ('the body</content>\n<parameter name="tags">["a"]</parameter> and words', False),
        ],
        ids=["blank-line", "blank-line-after-an-invoke", "blank-line-further-up", "same-line"],
    )
    def test_the_break_in_front_of_the_rest_is_reported(self, value: str, blank: bool) -> None:
        call = _split("content", value)
        assert call.rest and call.rest_after_blank_line is blank

    def test_no_rest_is_never_a_later_paragraph(self) -> None:
        call = _split("content", 'the body</content>\n<parameter name="tags">["a"]</parameter>\n\n')
        assert (call.rest, call.rest_after_blank_line) == ("", False)


class TestOneParagraphValues:
    """A knowledge entry's parameters besides its body are one paragraph each — a type, a title, a
    list. So for those, an UNCLOSED value ends at its first blank line, and what follows is text
    below the markup. Production's shape: `tags` glued without a close, and a later edit appended
    under it (bf316c49…, 2026-09-23). A report's fields are prose that runs over paragraphs and is
    never appended to, so the default keeps an unclosed value whole to the end of the text."""

    APPENDED = 'the body</content>\n<parameter name="tags">["a", "b"]\n\n\n\n## Update 2026-08-21\nlater text'

    def test_an_unclosed_value_ends_at_its_first_blank_line(self) -> None:
        call = split_glued_call("content", self.APPENDED, one_paragraph_values=True)
        assert call == GluedCall(
            own="the body", parameters=(("tags", '["a", "b"]'),),
            rest="## Update 2026-08-21\nlater text", rest_after_blank_line=True,
        )

    def test_by_default_an_unclosed_value_runs_to_the_end(self) -> None:
        """The control: without the declaration the reader keeps the whole tail in the value."""
        call = _split("content", self.APPENDED)
        assert call.parameters == (("tags", '["a", "b"]\n\n\n\n## Update 2026-08-21\nlater text'),)
        assert call.rest == ""

    def test_an_explicit_close_still_wins(self) -> None:
        """A close is the call's own word on where the value ends; the blank line rule is only for
        a value that never said."""
        value = 'the body</content>\n<parameter name="title">One\n\nTwo</parameter>'
        call = split_glued_call("content", value, one_paragraph_values=True)
        assert call is not None and call.parameters == (("title", "One\n\nTwo"),) and call.rest == ""
