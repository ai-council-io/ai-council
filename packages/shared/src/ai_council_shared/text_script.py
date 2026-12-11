"""Which writing systems a piece of text is in — the one language fact this system can check.

## Why script and not language

"Is this question in Russian" is not answerable here without a dependency this project does not
want and a confidence nobody would act on. "Which Unicode scripts do the letters of this text
belong to" is answerable exactly, with no model and no corpus — and it is the fact that matters,
because the defect AF-260 measured is a boundary between writing systems: an English question
does not reach a Russian-titled entry within the first 200 of 1492, in either direction, and no
amount of language nuance changes that.

So the claim this module supports is deliberately narrow: it says what is IN the text, and the
model registry says what a model REPRESENTS (`EmbeddingModel.scripts`). The comparison of two
checkable facts is what lets retrieval state its own limit instead of returning a silence that
an agent will read as "the project does not know this".

## Any script, never a list of supported ones

A script is the Unicode Script property of a letter, named by its long Unicode name in lower case
(`latin`, `cyrillic`, `greek`, `han`, `old_italic`). Nothing here enumerates scripts: a letter's
candidate name is read from its Unicode character name and CONFIRMED by the `regex` engine's
`\\p{Script=…}`, so the answer is either Unicode's own or empty. This module once knew two
scripts, and every reader built on it inherited "the other alphabet" — a phrase with no meaning
on a base holding three (defect 77534ec1).

What it does not do: name a letter whose character name does not carry its script (a few modifier
letters, e.g. `ʰ`) — such a letter counts for no script, as punctuation does.

## Why "mixed" is a value and not a rounding

Real questions in this base look like «почему у события телеметрии две оси времени» and
«как выразить полное отсутствие дедлайна для стримингового grpc-вызова». The second is Cyrillic
prose carrying Latin identifiers, and calling it "latin" because it contains `grpc` would be as
wrong as calling it "cyrillic" and ignoring that the identifiers are what a code search would
match. Both scripts are present; the honest answer names both.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from functools import lru_cache
from typing import Final

import regex

__all__ = ["CYRILLIC", "LATIN", "script_label", "script_of", "script_of_letter", "scripts_in"]

LATIN: Final = "latin"
CYRILLIC: Final = "cyrillic"

#: Character-name prefixes that are not the name of the script they stand for.
_NAME_PREFIX_SCRIPT: Final = {"cjk": "han"}


def _confirmed(letter: str, candidate: str) -> bool:
    try:
        return regex.fullmatch(rf"\p{{Script={candidate}}}", letter) is not None
    except regex.error:  # not a script name at all
        return False


@lru_cache(maxsize=8192)
def script_of_letter(letter: str) -> str:
    """The Unicode script of one letter, lower case (`latin`, `han`, `old_italic`); `""` for a non-letter.

    The candidates are runs of words of the character name, longest first (`OLD ITALIC LETTER A`
    tries `old_italic_letter_a` … `old_italic` …), each kept only if `\\p{Script=…}` matches the
    letter itself — a wrong candidate cannot be returned, only an unconfirmed one dropped.
    """
    if len(letter) != 1 or not letter.isalpha():
        return ""
    words = unicodedata.name(letter, "").lower().replace("-", " ").split()
    if words and words[0] in _NAME_PREFIX_SCRIPT and _confirmed(letter, _NAME_PREFIX_SCRIPT[words[0]]):
        return _NAME_PREFIX_SCRIPT[words[0]]
    for start in range(len(words)):
        for end in range(len(words), start, -1):
            candidate = "_".join(words[start:end])
            if _confirmed(letter, candidate):
                return candidate
    return ""


def _letter_counts(text: str) -> Counter[str]:
    return Counter(s for s in map(script_of_letter, text) if s)


def scripts_in(text: str) -> frozenset[str]:
    """Every writing system with at least one letter in ``text``.

    A set rather than one answer because a text can genuinely be in two, and the caller —
    "can the collection's model reach this" — has a different right answer for each case than a
    forced choice would give it.
    """
    return frozenset(_letter_counts(text))


def script_of(text: str) -> str:
    """The dominant writing system of ``text``: a script name, ``"mixed"`` or ``""``.

    Dominance is by letter count, not by presence, so one identifier inside a sentence of prose
    does not decide the sentence. When the two most frequent scripts are within a fifth of each
    other the text is called mixed rather than forced into whichever won by two characters — a
    near-tie is a genuine property of the bilingual prose this base is written in, and reporting
    it as a clean answer would be the confident kind of wrong.

    Empty string for text with no letters at all: a number, a path, a punctuation string. That
    is not "latin by default", and treating it as one would make every FQN-shaped query look
    like a language claim.
    """
    ranked = _letter_counts(text).most_common(2)
    if not ranked:
        return ""
    if len(ranked) == 1:
        return ranked[0][0]
    (top, first), (_, second) = ranked
    if (first - second) * 5 < first + second:
        return "mixed"
    return top


def script_label(script: str) -> str:
    """How a script is named to a person: `old_italic` → `Old Italic`."""
    return script.replace("_", " ").title()
