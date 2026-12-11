"""An entry's own section headings are prose, and prose had no route to the lexical index.

`stamp_search_tokens` already carries `body_terms` — but `body_terms` comes from `_IDENTIFIER`,
which is built to reject prose. Measured by session f2 on this base: **4 449 of 4 843 section
headings (91.9 %) yield no identifier-shaped term at all**, so a body's own table of contents
could not be matched by any query.
"""
from __future__ import annotations

from ai_council_shared.identifier_tokens import (
    BODY_TERMS_FIELD,
    SEARCH_PREFIXES_FIELD,
    SEARCH_TOKENS_FIELD,
    SECTION_WORDS_FIELD,
    stamp_search_tokens,
)
from ai_council_shared.subject_terms import section_heading_words, subject_terms_ranked

BODY = """\
Some opening prose.

## What was broken, and the two calls that showed it

More prose here.

### The delivery cliff

Text.

# A top-level heading
"""


def test_headings_become_words_the_identifier_rule_cannot_see() -> None:
    """The control that makes this worth having: the existing extractor returns nothing."""
    assert subject_terms_ranked(BODY, limit=20) == ()

    words = section_heading_words(BODY)

    assert "broken" in words
    assert "delivery" in words
    assert "cliff" in words


def test_words_are_deduplicated_and_lowercased_in_order() -> None:
    words = section_heading_words("## Delivery\n\n## The delivery cliff\n")

    assert words == ("delivery", "the", "cliff")


def test_prose_outside_a_heading_is_ignored() -> None:
    """Control: this is a table of CONTENTS, not a word list — the body already has one."""
    assert section_heading_words("just a paragraph mentioning delivery\n") == ()


def test_a_code_comment_is_not_a_heading() -> None:
    """`# do the thing` inside a fence matches an ATX heading exactly, and this base is dense
    with fenced examples. Without the fence strip the index fills with the vocabulary of sample
    code rather than of section titles."""
    body = "## Real heading\n\n```python\n# calculate the widget cache\nx = 1\n```\n"

    words = section_heading_words(body)

    assert "real" in words
    assert "heading" in words
    assert "widget" not in words
    assert "calculate" not in words


def test_a_tilde_fence_is_stripped_too() -> None:
    body = "## Kept\n\n~~~\n# discarded comment\n~~~\n"

    assert "discarded" not in section_heading_words(body)


def test_one_and_two_letter_words_are_dropped() -> None:
    """A one- or two-letter token cannot expand and would sit in the index attached to
    everything — the same rule `tokenize_identifier` applies for the same reason."""
    assert section_heading_words("## To do it a bit\n") == ("bit",)


def test_the_words_reach_the_token_fields() -> None:
    """The seam: producing the field is not shipping it."""
    payload = stamp_search_tokens({
        "title": "An entry", SECTION_WORDS_FIELD: "delivery cliff",
    })

    assert "delivery" in payload[SEARCH_TOKENS_FIELD]
    assert "cliff" in payload[SEARCH_PREFIXES_FIELD]


def test_both_extra_sources_survive_together() -> None:
    """Control against the shape that ate this before: a writer filling one field and losing the
    other. Body terms and section words must BOTH reach the tokens."""
    payload = stamp_search_tokens({
        "title": "An entry",
        BODY_TERMS_FIELD: "avg_lcom",
        SECTION_WORDS_FIELD: "delivery",
    })

    tokens = payload[SEARCH_TOKENS_FIELD]
    assert "avg" in tokens and "lcom" in tokens
    assert "delivery" in tokens


def test_every_heading_level_counts_not_only_the_second() -> None:
    """Depth here tracks an author's habit, not a section's importance.

    Measured by session f2: 63.2 % of entries carrying a single `##` carry more than three `###`
    under it. A rule that took only `##` "because they matter more" would discard two thirds of
    the structure in a third of the corpus.
    """
    body = "# Top\n\n## Middle\n\n### Deepest\n\n#### Deeper still\n"

    words = section_heading_words(body)

    assert {"top", "middle", "deepest", "deeper", "still"} <= set(words)
