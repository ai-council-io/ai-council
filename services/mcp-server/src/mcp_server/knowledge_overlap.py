"""Do two knowledge entries say the same thing? — the body measure behind a "likely duplicate".

## What it does not do

- It reads words, not meaning. Two entries saying the same thing in different words share no
  five-word run and score low; a paraphrase is called distinct.
- It cannot tell two records of one DATA series apart. Runs of one benchmark stored as JSON share
  their keys and often half their values (the same side B, the same task), and short numbers are
  not words here. Measured 2026-11-13 on 108 raw-data entries of the keycloak benchmark: 284 of
  5 778 pairs at or above the floor, distinct runs at 0.60–0.80. The store receipt decides such
  entries by the files they record (`mcp_server.knowledge_files.listed_file_digests`) before it
  asks this measure.
- A short body that is mostly a shared template reads as its template: the measure sees what the
  text holds, and there the text holds little else.
- Its floor was measured on prose: the 44 merges the knowledge curator performed, four projects,
  2026-08-20 (`knowledge/note/86a14cecf7ae4ccc801d3fc971847e0f`). Distinct pairs reached 0.12, genuine near-duplicates
  started at 0.35, and 0.25 sits in that empty band.

## Why it exists

The knowledge vector is built from the title and the type only (ADR-077) — right for retrieval and
blind to the body. ADR-079 found the curator merging entries on that number alone (37 of 44 merges
destroyed a distinction) and put this measure between the candidate and the write. The curator went
with KC-2.21, and the measure with it; the store receipt kept asking the vector alone and offered a
ready `merge_knowledge` for four different articles of one series (defect 7a99f9e4). Measured on the
pairs that defect names: 0.000–0.060.

## The measure

Word 5-grams, normalised by the SMALLER side (containment, not Jaccard). Shingles rather than a bag of
words, because shared vocabulary is what a project's entries always have; containment rather than
Jaccard, because a short entry wholly inside a longer one IS a duplicate. Bodies shorter than one
shingle are compared as canonical word sequences: identical or not.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = ["MEASURED_BODY_AGREEMENT_FLOOR", "SHINGLE_SIZE", "body_containment"]

#: Words per shingle: long enough that two texts about different subjects share none by accident,
#: short enough to survive the paraphrase a rewritten note goes through.
SHINGLE_SIZE: Final = 5

#: The containment at which two bodies hold one piece of knowledge — measured, see the module
#: docstring and `tests/reference/corpora/merge_body_gate.json`. Re-measure, do not move it.
MEASURED_BODY_AGREEMENT_FLOOR: Final = 0.25

#: Runs of word characters — letters of any script, digits, `_` — of at least three characters,
#: case-folded. Shorter ones are articles, prepositions and markdown noise. Any script: the class
#: used to be Latin and Cyrillic only, and a body in Greek or Arabic yielded no word at all, so the
#: duplicate check could not see it (defect 77534ec1). What it cannot do: split a language written
#: without spaces (Chinese, Japanese) — a run there is a whole phrase, and two such bodies agree
#: only where whole phrases repeat.
_WORD = re.compile(r"\w{3,}")

#: Every run of word characters, however short — what a body too small to shingle is compared by.
#: Under `_WORD` two unrelated diagrams both reduce to ["flowchart"] and read as identical.
_ANY_WORD = re.compile(r"\w+")


def _words(text: str) -> list[str]:
    return [match.group(0).lower() for match in _WORD.finditer(text or "")]


def _shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + SHINGLE_SIZE]) for i in range(len(words) - SHINGLE_SIZE + 1)}


def _canonical(text: str) -> str:
    return " ".join(match.group(0).lower() for match in _ANY_WORD.finditer(text or ""))


def body_containment(left: str, right: str) -> float:
    """How much of the SMALLER body's word runs also stand in the larger one, 0.0–1.0.

    Symmetric. An empty body agrees with nothing, another empty body included: no evidence must
    never read as "identical".
    """
    left_words, right_words = _words(left), _words(right)
    if not left_words or not right_words:
        return 0.0
    if min(len(left_words), len(right_words)) < SHINGLE_SIZE:
        return 1.0 if _canonical(left) == _canonical(right) else 0.0
    left_grams, right_grams = _shingles(left_words), _shingles(right_words)
    return len(left_grams & right_grams) / min(len(left_grams), len(right_grams))
