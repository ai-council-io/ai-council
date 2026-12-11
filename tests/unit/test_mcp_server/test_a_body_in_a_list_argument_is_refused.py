"""A paragraph that lands in a list argument is refused, not split (AF-211).

## The failure

`_to_list` splits any bare string on commas. One live entry carried **17** `affected_patterns`
that were fragments of prose — `'C# mis-routes to `cli` → 0 findings).\\n2. Step 2.8 ...'` —
because a body reached the argument and met `val.split(",")`.

Nothing rejected it, so the fragments were stored, delivered, re-counted as dead anchors on
every read, and left for a human to sort.

## Why a newline, and not length or spaces

`_to_list` feeds four kinds of argument — patterns, tags, cited files, source FQNs — and all
four are identifiers. FQNs carry no newline, so a pattern matching one never needs a literal
newline either; a regex that wants one writes the two-character escape `\\n`, which is not a
newline and passes untouched.

Length is not a discriminator: a real FQN is long. Nor is a space: a file path may hold one.
The newline is the only sign that separates a list the caller typed from a body that landed in
the wrong argument, and it is a property of what these values ARE rather than a threshold
somebody picked.

## Why refusing beats splitting

The refusal reaches an agent that can fix it in the same turn — the whole reason this surface
answers in text. And nothing is discarded: the body is still in the caller's hands, and
omitting the argument is a supported way to store the entry, because the write then infers
anchors from the title and body (AF-212).
"""

from __future__ import annotations

import pytest

# The rule moved to the shared module the stored-data repairs read call markup with (ADR-144);
# the MCP tool imports it under this same name.
from ai_council_shared.tool_arguments import to_list as _to_list
from mcp_server.tools import knowledge_tool

_BODY = "C# mis-routes to `cli`, 0 findings).\n2. Step 2.8, then the rest, and more"


class TestABodyIsRefused:
    def test_a_string_with_a_newline_does_not_become_a_list(self) -> None:
        with pytest.raises(ValueError) as raised:
            _to_list(_BODY)

        message = str(raised.value)
        assert "newline" in message, (
            f"the caller has to know WHICH property refused their input; got {message!r}"
        )

    def test_the_refusal_shows_what_was_passed_and_what_to_do(self) -> None:
        with pytest.raises(ValueError) as raised:
            _to_list(_BODY)

        message = str(raised.value)
        assert "C# mis-routes" in message, (
            f"a refusal that does not echo the input leaves the caller guessing; got {message!r}"
        )
        assert "JSON array" in message and "omit the argument" in message, (
            "both repairs must be named — the second is what makes the refusal lossless, "
            f"because anchors are inferred when none are given; got {message!r}"
        )


class TestWhatMustStillWork:
    def test_a_plain_comma_separated_list_is_unaffected(self) -> None:
        """The control. Without it, a version refusing every string would pass the above."""
        assert _to_list("graph_service.domain.knowledge, ui/src/Page.tsx") == [
            "graph_service.domain.knowledge", "ui/src/Page.tsx",
        ]

    def test_a_regex_escape_is_two_characters_and_survives(self) -> None:
        r"""`\n` in a pattern is a backslash and an `n`, not a newline."""
        assert _to_list(r"a\nb") == [r"a\nb"]

    def test_a_json_array_is_still_parsed(self) -> None:
        assert _to_list('["a", "b"]') == ["a", "b"]

    def test_a_real_list_is_passed_through(self) -> None:
        assert _to_list(["a", "b"]) == ["a", "b"]

    def test_a_path_with_a_space_is_still_a_path(self) -> None:
        """Spaces were the other candidate sign, and they are legitimate in a file path."""
        assert _to_list("ui/src/My Page.tsx") == ["ui/src/My Page.tsx"]

    def test_empty_and_none_stay_empty(self) -> None:
        assert _to_list("") == []
        assert _to_list(None) == []


class TestBothSpellingsOfOneListAgree:
    """One logical input written two ways must not produce two types (found by session 0d).

    `_to_list` is annotated `-> list[str]` and its docstring opens with "Coerce". The JSON
    branch did not: `'[1, 2]'` returned ints while `[1, 2]` returned strings — silently, under
    a promise. It predates the AF-211 rewrite; it is fixed here because the rewrite is what
    put the word "Coerce" over it, and a reader takes the word from the docstring.
    """

    def test_json_ints_come_back_as_strings_like_the_list_branch(self) -> None:
        assert _to_list("[1, 2]") == _to_list([1, 2]) == ["1", "2"]

    def test_a_multiline_json_array_is_still_parsed(self) -> None:
        """The order of the branches is load-bearing: JSON is tried BEFORE the newline check."""
        assert _to_list('[\n  "a",\n  "b"\n]') == ["a", "b"]


class TestBothRefusalsSpeakOneLanguage:
    def test_malformed_json_explains_the_callers_mistake(self) -> None:
        with pytest.raises(ValueError) as raised:
            _to_list("[abc")

        message = str(raised.value)
        assert "malformed" in message and "JSON array" in message, (
            "the raw JSONDecodeError describes the parser's frustration, not what the caller "
            f"should do; got {message!r}"
        )

    def test_json_that_is_not_a_list_says_which_type_arrived(self) -> None:
        with pytest.raises(ValueError) as raised:
            _to_list('[1, 2][0]')

        assert "not a list" in str(raised.value) or "malformed" in str(raised.value)


def test_the_tool_reads_lists_through_the_shared_rule() -> None:
    """One rule, one implementation: a copy in the tool would drift from the repairs' reading."""
    assert knowledge_tool._to_list is _to_list  # noqa: SLF001
