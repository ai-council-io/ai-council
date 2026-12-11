"""A placed finding keeps the code it was placed on: the new-side lines the reviewer saw.

Placement matches the model's verbatim quote against the diff, so at that moment the
code knows exactly which lines a finding is about. The excerpt is cut from the SAME
hunk the quote was found in — never from the file, never from another hunk — so what
a reader is shown is the code the judgement was made on (ADR-160).

The inputs below are chosen so a wrong version answers differently:

* a hunk with a REMOVED line between context lines — an excerpt that kept it would
  show code that is not in the reviewed commit;
* lines whose CONTENT starts with a marker character (`-1`, `+x`) — stripping the
  marker more than once, or not at all, changes the code shown;
* a `\\ No newline at end of file` note inside a hunk — counting it as a line moves
  every line after it by one, both the finding's place and its excerpt.
"""

from __future__ import annotations

import logging

import pytest
from review_service.domain.anchoring import Hunk, anchor_fragment
from review_service.domain.excerpt import (
    CONTEXT_LINES,
    FOCUS_CAP,
    LINE_CAP,
    LINE_CUT_MARK,
    Excerpt,
    ExcerptLine,
    decode_excerpt,
    encode_excerpt,
)

MAIN = Hunk(
    file_path="api/main.py",
    new_start=10,
    lines=(
        " def handler():",
        "-    return legacy()",
        "+    return db.query('select 1')",
        "     return None",
    ),
)
VIEWS = Hunk(
    file_path="api/views.py",
    new_start=40,
    lines=(" class View:", "+    render(db.query('select 2'))"),
)


def _texts(excerpt: Excerpt | None) -> list[str]:
    assert excerpt is not None, "a placed finding came back without its code"
    return [line.text for line in excerpt.lines]


def test_the_excerpt_is_the_new_side_around_the_quote() -> None:
    anchor = anchor_fragment(
        "return db.query('select 1')", hunks=[MAIN, VIEWS], claimed_file="api/main.py",
    )

    assert anchor.place is not None and anchor.place.line == 11
    assert anchor.excerpt == Excerpt(
        start_line=10,
        lines=(
            ExcerptLine(text="def handler():", added=False),
            ExcerptLine(text="    return db.query('select 1')", added=True),
            ExcerptLine(text="    return None", added=False),
        ),
        focus_first=11,
        focus_last=11,
        omitted=0,
    )


def test_a_removed_line_is_never_shown_as_code() -> None:
    anchor = anchor_fragment(
        "return db.query('select 1')", hunks=[MAIN], claimed_file="api/main.py",
    )
    assert "    return legacy()" not in _texts(anchor.excerpt)


def test_a_relocated_quote_shows_the_code_of_the_file_it_was_found_in() -> None:
    anchor = anchor_fragment(
        "render(db.query('select 2'))", hunks=[MAIN, VIEWS], claimed_file="api/main.py",
    )

    assert anchor.place is not None and anchor.place.file_path == "api/views.py"
    assert _texts(anchor.excerpt) == ["class View:", "    render(db.query('select 2'))"]
    assert anchor.excerpt is not None and anchor.excerpt.start_line == 40


def test_an_unplaced_finding_has_no_excerpt() -> None:
    anchor = anchor_fragment("nowhere()", hunks=[MAIN], claimed_file="api/main.py")
    assert anchor.place is None
    assert anchor.excerpt is None


def test_the_context_is_bounded_on_both_sides() -> None:
    above = tuple(f" line_{n}" for n in range(10))
    below = tuple(f" tail_{n}" for n in range(10))
    hunk = Hunk(file_path="a.py", new_start=1, lines=(*above, "+target()", *below))

    anchor = anchor_fragment("target()", hunks=[hunk], claimed_file="a.py")

    assert anchor.place is not None and anchor.place.line == 11
    texts = _texts(anchor.excerpt)
    assert texts == [
        *(f"line_{n}" for n in range(10 - CONTEXT_LINES, 10)),
        "target()",
        *(f"tail_{n}" for n in range(CONTEXT_LINES)),
    ]
    assert anchor.excerpt is not None and anchor.excerpt.start_line == 11 - CONTEXT_LINES


def test_a_long_quote_is_cut_and_the_rest_counted() -> None:
    quoted = [f"step_{n}()" for n in range(FOCUS_CAP + 6)]
    hunk = Hunk(
        file_path="a.py", new_start=1,
        lines=(" before()", *(f"+{text}" for text in quoted), " after()"),
    )

    anchor = anchor_fragment("\n".join(quoted), hunks=[hunk], claimed_file="a.py")

    excerpt = anchor.excerpt
    assert excerpt is not None
    assert excerpt.omitted == 6
    assert excerpt.focus_first == 2
    assert excerpt.focus_last == 1 + FOCUS_CAP
    # No context after a cut quote: the line after it is still a quoted line.
    assert _texts(excerpt)[-1] == f"step_{FOCUS_CAP - 1}()"
    assert "after()" not in _texts(excerpt)


def test_the_marker_is_stripped_exactly_once() -> None:
    hunk = Hunk(
        file_path="a.py", new_start=5,
        lines=(" +x_is_context", "+-1", "+    indented()", ""),
    )

    anchor = anchor_fragment("-1", hunks=[hunk], claimed_file="a.py")

    assert _texts(anchor.excerpt) == ["+x_is_context", "-1", "    indented()", ""]
    excerpt = anchor.excerpt
    assert excerpt is not None
    assert [line.added for line in excerpt.lines] == [False, True, True, False]


def test_a_no_newline_note_is_neither_shown_nor_counted() -> None:
    """`\\ No newline at end of file` sits on neither side of a change. Counted as a line,
    it moves every line after it by one — the finding's place as much as its code."""
    hunk = Hunk(
        file_path="a.py", new_start=5,
        lines=(
            "-old_last()",
            "\\ No newline at end of file",
            "+new_last()",
            "+another()",
        ),
    )

    anchor = anchor_fragment("another()", hunks=[hunk], claimed_file="a.py")

    assert anchor.place is not None and anchor.place.line == 6
    assert _texts(anchor.excerpt) == ["new_last()", "another()"]


def test_a_very_long_line_is_cut_and_says_so() -> None:
    long = "x" * (LINE_CAP + 50)
    hunk = Hunk(file_path="a.py", new_start=1, lines=(f"+{long}",))

    anchor = anchor_fragment(long, hunks=[hunk], claimed_file="a.py")

    (text,) = _texts(anchor.excerpt)
    assert text == "x" * LINE_CAP + LINE_CUT_MARK


# --- the stored form ------------------------------------------------------------------


def test_an_excerpt_survives_its_encoding() -> None:
    anchor = anchor_fragment(
        "return db.query('select 1')", hunks=[MAIN], claimed_file="api/main.py",
    )
    assert anchor.excerpt is not None

    assert decode_excerpt(encode_excerpt(anchor.excerpt)) == anchor.excerpt


def test_an_absent_excerpt_is_none_and_not_an_error(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert decode_excerpt(None) is None
        assert decode_excerpt("") is None
    assert not caplog.records, "absence is ordinary and must not be logged as a fault"


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        '{"v": 99, "start": 1, "lines": [["a", 1]], "focus": [1, 1]}',
        '{"v": 1, "start": 1, "lines": [["a", 1]], "focus": [2, 2]}',
        '{"v": 1, "start": 0, "lines": [["a", 1]], "focus": [0, 0]}',
        '{"v": 1, "start": 1, "lines": [], "focus": [1, 1]}',
        '{"v": 1, "start": 1, "lines": [["a"]], "focus": [1, 1]}',
    ],
)
def test_an_unreadable_excerpt_is_none_and_logged(
    raw: str, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert decode_excerpt(raw) is None
    assert any("excerpt could not be read" in r.getMessage() for r in caplog.records)
