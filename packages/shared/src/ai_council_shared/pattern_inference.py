"""Guess a knowledge entry's anchors from its own text, when the author gave none.

An entry with no ``affected_patterns`` reaches no file: no hook delivers it, and it is findable
only by explicit search. Measured on this project 2026-08-23 — 27 of 994 live entries are in
that state, holding zero ``:DOCUMENTS`` edges between them, and among them three ``decision``
and two ``procedure`` entries, the types written specifically to be delivered.

This heuristic used to live inside ``mcp_server/tools/knowledge_tool.py`` and therefore ran for
exactly one surface. A person creating an entry through the UI got no inference and no warning:
the form counts itself valid on title and body alone, the dialog defaults the anchor field to
``[]``, and the REST route passes whatever it is given. The rescue existed only for the caller
that needed it least — an agent reads its own tool output and can fix the entry in the same
turn, while a person sees "saved" and leaves. (Found by session 0d; the surface asymmetry is
f2's phrasing.)

So it lives here, where the write operation can call it regardless of who asked. A guess is
still a guess — see the accuracy note on :func:`infer_patterns_from_text` — but a guessed
anchor that reaches the wrong file is visible and fixable, while no anchor at all is silent.
"""
from __future__ import annotations

import re

__all__ = [
    "MAX_INFERRED_PATTERNS",
    "infer_patterns_from_text",
]

#: A dotted path of at least two segments — ``graph_service.domain.knowledge``.
#: A URL, cut out before anchors are read. Deliberately greedy about the scheme-led form and
#: nothing else: a bare `example.org` in prose is indistinguishable from a module path, and
#: guessing which one an author meant is exactly what this module refuses to do.
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+")

_DOTTED_PATH = re.compile(r"\b([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*){1,})\b")


def _is_abbreviation(dotted: str) -> bool:
    """``i.e``, ``e.g``, ``a.k.a`` — a dotted run whose every segment is one character.

    Prose, not a path: no module this codebase names is spelled that way, and such a run is
    exactly what a Latin abbreviation looks like to `_DOTTED_PATH`. It is not a harmless dead
    anchor either — `.*e\\.g.*` matches `package.gradle` and `service.go` — so it is dropped
    before it becomes one. Found by a ticket-distillation job that had to clear `.*i\\.e.*` from
    its own note by hand (System Health → Agent impediments, 2026-09-16).
    """
    return all(len(segment) == 1 for segment in dotted.split("."))

#: A class name ending in one of the suffixes this codebase actually uses.
_CLASS_NAME = re.compile(
    r"\b([A-Z][a-zA-Z0-9]+"
    r"(?:Service|Handler|Client|Worker|Repository|Manager|Factory|Builder))\b",
)

#: Cap on how many guesses one entry may carry.
#:
#: Not a performance limit — a legibility one. Ten wrong anchors can be read and corrected;
#: fifty cannot, and an author faced with fifty will delete them all rather than sort them.
MAX_INFERRED_PATTERNS = 10


def infer_patterns_from_text(title: str, content: str) -> list[str]:
    """Anchors this text probably refers to, best effort, possibly empty.

    Deliberately conservative in shape rather than in count: it proposes only things that look
    like identifiers a reader would recognise — dotted module paths and suffixed class names —
    and never tries to infer intent from prose. A wrong guess costs the author one edit; a
    guess drawn from prose would cost them trust in the whole field.

    What it does NOT tell apart: a dotted run of real words from a module path. "config.yaml"
    and "graph_service.domain" look the same to it, so a file name in prose still becomes an
    anchor (usually the right one); only abbreviations made of single letters — "i.e.",
    "e.g." — are recognised as prose by their shape (see :func:`_is_abbreviation`).

    Returns at most :data:`MAX_INFERRED_PATTERNS` deduplicated patterns, in the order they
    first appear, so the anchor closest to the entry's subject tends to come first — the title
    is scanned before the body for exactly that reason.
    """
    # URLs first, because a hostname is a dotted lowercase run and `_DOTTED_PATH` cannot tell
    # `gitlab.example.com` from `services.ticketing.adapter`. Anchors bind to code-entity FQNs, so
    # a hostname is not a weak anchor — it is a permanently dead one, and a dead anchor is
    # counted forever as reach the entry does not have. Measured on this project's own base:
    # entries whose body cited a forge issue were anchored to the forge's hostname.
    text = _URL.sub(" ", f"{title} {content}")

    seen: set[str] = set()
    patterns: list[str] = []

    for pattern_re in (_DOTTED_PATH, _CLASS_NAME):
        for match in pattern_re.finditer(text):
            if pattern_re is _DOTTED_PATH and _is_abbreviation(match.group(1)):
                continue
            candidate = f".*{re.escape(match.group(1))}.*"
            if candidate not in seen:
                seen.add(candidate)
                patterns.append(candidate)

    return patterns[:MAX_INFERRED_PATTERNS]
