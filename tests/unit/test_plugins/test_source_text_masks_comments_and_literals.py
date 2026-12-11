"""`source_text.masked` blanks comments and literals and nothing else (ADR-204).

The ORM parsers count brackets on the mask, so a bracket inside a string or a comment must not
count, and every index into the mask must be an index into the source. Pinned before the mask
was rewritten for speed (2026-10-13: the character loop took 2.0 s over 2 000 of keycloak's Java
files), so the faster version is held to the same answers.
"""

from __future__ import annotations

import pytest
from ai_council_plugins.data_layer.source_text import masked

CASES = [
    # (source, mask)
    ('a("x)y")b', 'a("   ")b'),
    ("a('(')b", "a(' ')b"),
    ("x // ) comment\ny", "x             \ny"),
    ("x /* ( \n ) */ y", "x      \n      y"),
    ('q = """\n(text)\n""" + 1', 'q = """\n      \n""" + 1'),
    ('s = "esc\\"(" + t', 's = "      " + t'),
    ('open "unterminated (\nnext(', 'open "              \nnext('),
    ("/* never closed ( \n x", "                  \n  "),
    ('"" + ""', '"" + ""'),
]


@pytest.mark.parametrize(("source", "expected"), CASES)
def test_a_literal_or_comment_is_blanked_and_its_length_kept(source: str, expected: str) -> None:
    out = masked(source)
    assert out == expected
    assert len(out) == len(source)


def test_backticks_are_literals_only_when_asked() -> None:
    source = "f(`a)b\n(c`)"
    assert masked(source) == source
    assert masked(source, backticks=True) == "f(`   \n  `)"


def test_a_large_source_is_masked_in_time() -> None:
    """The mask is linear: a megabyte of mixed code, strings and comments well under a second."""
    import time

    chunk = 'class A { // note (\n  String s = "x(y)"; /* c ( */ int f() { return 1; }\n}\n'
    source = chunk * (1_000_000 // len(chunk))
    started = time.monotonic()
    out = masked(source)
    assert len(out) == len(source)
    assert time.monotonic() - started < 1.0
