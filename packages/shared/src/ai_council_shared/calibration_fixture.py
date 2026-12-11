"""The facts a calibration fixture rests on, checked in the checkout the reviewer reads (KC-2.36).

## What it does not do

- Judge meaning. A fact is a piece of text that is, or is not, in one file — a signature, a class
  line. That a method belongs to the class the fixture names is the code graph's word, read when the
  fixture is drawn; here only the words are checked.
- Read anything. The caller hands it a reader of the checkout's files; a file the reader cannot read
  is a fact that does not hold, never one that does.
- Tell layout that means something from layout that does not. Runs of whitespace, the space inside a
  bracket and a trailing comma before a closing one are layout (a signature split over lines is the
  signature on one); everything else is a word. Measured 2026-10-16 on ai_council: 382 of 400 graph
  signatures are found in their files by this rule; the rest carry a comment or a default the graph
  writes otherwise, and their fixtures are dropped, never scored.

## What it does

A fixture (`graph_service.domain.claim_review_fixtures`) is an entry built from the code graph, whose
known answer is true by construction — but only on code the graph describes, and the graph can lag the
line or carry a working tree's uncommitted code. So its facts travel with it, and the orchestrator
checks them in the checkout before the reviewer is given the entry (`unmet_facts`): a fixture whose
facts do not hold on that commit is closed with the reason and is no known answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: Characters a name is made of — a fact that starts or ends with one must not touch another there.
_NAME_CHAR = re.compile(r"[A-Za-z0-9_]")

#: How a probe whose fixture's facts do not hold at the checkout is closed — the words that open its
#: cause, so the score counts it apart from the answers (`claim_review_calibration.score_calibration`).
UNMET_CAUSE = "the calibration fixture's statement does not hold at this checkout, so it is no known answer"


@dataclass(frozen=True)
class FixtureFact:
    """A piece of text that is (``present``) or is not in ``path`` — the path as the graph stores it."""

    path: str
    text: str
    present: bool


def normalised(text: str) -> str:
    """``text`` with its layout taken out and its words kept: whitespace runs as one space, no space
    just inside a bracket, no trailing comma before a closing bracket."""
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"([(\[{]) ", r"\1", text)
    text = re.sub(r" ([)\]}])", r"\1", text)
    return re.sub(r",([)\]}])", r"\1", text)


def _found(source: str, text: str) -> bool:
    """Whether ``text`` is in ``source`` as whole words: not glued to a longer name at either end."""
    start = source.find(text)
    while start >= 0:
        end = start + len(text)
        before = start > 0 and bool(_NAME_CHAR.match(text[0])) and bool(_NAME_CHAR.match(source[start - 1]))
        after = end < len(source) and bool(_NAME_CHAR.match(text[-1])) and bool(_NAME_CHAR.match(source[end]))
        if not before and not after:
            return True
        start = source.find(text, start + 1)
    return False


def fact_holds(source: str, fact: FixtureFact) -> bool:
    """Whether ``fact`` is true of a file whose text is ``source``."""
    text = normalised(fact.text).strip()
    return bool(text) and _found(normalised(source), text) is fact.present


def unmet_facts(facts: Sequence[FixtureFact], read: Callable[[str], str | None]) -> list[str]:
    """Why the fixture's known answer does not hold in a checkout — [] when every fact holds.

    ``read`` gives a file's text by the path a fact names, or None when the checkout cannot give it.
    """
    if not facts:
        return ["the fixture names no fact to check"]
    texts: dict[str, str | None] = {}
    unmet: list[str] = []
    for fact in facts:
        if fact.path not in texts:
            texts[fact.path] = read(fact.path)
        source = texts[fact.path]
        if source is None:
            reason = f"{fact.path} could not be read in this checkout"
            if reason not in unmet:
                unmet.append(reason)
        elif not fact_holds(source, fact):
            where = "is no longer in" if fact.present else "is in"
            unmet.append(f"{fact.text!r} {where} {fact.path}")
    return unmet


def facts_to_json(facts: Sequence[FixtureFact]) -> str:
    """The facts as the fixture's node keeps them."""
    return json.dumps([{"path": f.path, "text": f.text, "present": f.present} for f in facts])


def facts_from_json(value: object) -> tuple[FixtureFact, ...]:
    """The facts a fixture keeps — as its node keeps them (JSON text) or as a payload carries them (a
    list); nothing that cannot be read is a fact."""
    if isinstance(value, list):
        found: object = value
    else:
        try:
            found = json.loads(str(value or "[]"))
        except ValueError:
            return ()
    if not isinstance(found, list):
        return ()
    return tuple(
        FixtureFact(path=str(f["path"]), text=str(f["text"]), present=f.get("present") is True)
        for f in found
        if isinstance(f, dict) and f.get("path") and f.get("text")
    )
