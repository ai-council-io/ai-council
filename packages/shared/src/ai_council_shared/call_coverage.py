"""What an absent CALLS edge means, per language — declared where call edges are read (ADR-158).

## What it does not do

It says what KIND of call edges the stored graph holds for a language, not how many a project got:
that count is on each Function (`call_sites`, `calls_resolved`). It cannot see a graph edited by
hand, and it trusts the stamp a function carries — a stamp is written by the analysis, from
`CALL_COVERAGE`, at the moment it writes the function. A language or a stamp it does not know is
read as `not_built`, never as covered.

## What it does

The readers of CALLS — the graph views at function and class level, `find_usages`, `find_path` —
put `call_coverage(languages, written)` beside their answer, so "no edge" can be read for what it
is:

- `exact`: an edge where the language's own rules name the function (ADR-158) — to each of several
  declarations the rules leave open (overloads of one arity, a PHP global name declared in several
  files), marked `candidates` and INFERRED (ADR-197); a call they could not resolve has no edge, so a
  missing edge does not mean there is no call;
- `heuristic`: edges matched by name with a confidence below 1 (Python) — an edge can be wrong and
  a call can be missing;
- `not_built`: no call edges at all.

The verdict comes from the graph, not from this module's map. Every Function an L3 run writes is
stamped `call_coverage` (`CALL_COVERAGE_PROPERTY`) with what its language's analysis built then,
and the reader counts the stamps of the project's functions. Measured 2026-09-23 on the stand just
rebuilt with the Java resolver: the ego graph of a Keycloak method declared "java: exact" beside
zero edges, because its graph had been written by the analysis before —

    MATCH (f:Entity {project_id: $keycloak}) WHERE f:Function
      RETURN f.language, f.call_coverage, count(*), count(f.call_sites)   -> java | NULL | 71878 | 0

A function without a stamp was written before stamps existed, and `UNSTAMPED_CALL_COVERAGE` says
what that analysis built. A project whose functions disagree — a file re-analysed by the hook after
the analysis changed — is told its weakest part, with the count.

`CALL_COVERAGE` is held against the producer by
`tests/unit/test_plugins/test_call_coverage_is_what_each_plugin_builds.py`, which runs every
language's real L3 over a method calling its sibling, derives the verdict from the edges that come
back, and checks that every function it wrote carries that verdict as its stamp.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


class CallCoverage(StrEnum):
    EXACT = "exact"
    HEURISTIC = "heuristic"
    NOT_BUILT = "not_built"


#: What each language's analysis builds today; the stamp every Function it writes carries.
CALL_COVERAGE: Mapping[str, CallCoverage] = MappingProxyType({
    "python": CallCoverage.HEURISTIC,
    "java": CallCoverage.EXACT,
    "kotlin": CallCoverage.EXACT,
    "typescript": CallCoverage.EXACT,
    "javascript": CallCoverage.EXACT,
    "c": CallCoverage.EXACT,
    "php": CallCoverage.EXACT,
    "csharp": CallCoverage.EXACT,
    "cpp": CallCoverage.EXACT,
    "rust": CallCoverage.EXACT,
})

#: The Function property the stamp is written under and read from.
CALL_COVERAGE_PROPERTY = "call_coverage"

#: What graphs written before functions carried a stamp hold: Python's name-matched call edges, and
#: nothing for any other language. It describes data already written, so it never moves — a
#: language whose analysis changes changes `CALL_COVERAGE`. Measured 2026-09-23 over every project
#: on the stand, before the first stamp was written:
#:
#:     MATCH (a:Entity)-[r:CALLS]->(b) WHERE a.language <> "python" RETURN count(r)      -> 0
UNSTAMPED_CALL_COVERAGE: Mapping[str, CallCoverage] = MappingProxyType({
    "python": CallCoverage.HEURISTIC,
})

#: Weakest first: a mixed graph is told what its weakest part can promise.
_STRENGTH = (CallCoverage.NOT_BUILT, CallCoverage.HEURISTIC, CallCoverage.EXACT)

_NOTES: Mapping[CallCoverage, str] = MappingProxyType({
    CallCoverage.EXACT: (
        "{language}: a call edge is drawn where the language's own rules name the function; where they "
        "leave several declarations of one name the call could reach (overloads of one arity, a global "
        "name declared in several files), an edge goes to each, marked `candidates` and INFERRED. A call "
        "they could not resolve has no edge, so a missing edge does not mean there is no call."
    ),
    CallCoverage.HEURISTIC: (
        "{language}: call edges are matched by name, with a confidence below 1 — an edge can be wrong, "
        "and a call can be missing."
    ),
    CallCoverage.NOT_BUILT: (
        "{language}: the analysis builds no call edges, so no call appears here for this language."
    ),
})

#: What the analysis that wrote a weaker part did, and what that leaves the reader — for a whole
#: graph, and for the part of a mixed one.
_DID: Mapping[CallCoverage, str] = MappingProxyType({
    CallCoverage.HEURISTIC: "matched call edges by name",
    CallCoverage.NOT_BUILT: "built no call edges for this language",
})
_SO_THE_GRAPH: Mapping[CallCoverage, str] = MappingProxyType({
    CallCoverage.HEURISTIC: "an edge can be wrong, and a call can be missing",
    CallCoverage.NOT_BUILT: "no call appears here",
})
_SO_THE_PART: Mapping[CallCoverage, str] = MappingProxyType({
    CallCoverage.HEURISTIC: "the calls they make can have a wrong edge or none",
    CallCoverage.NOT_BUILT: "the calls they make have no edge",
})

#: What re-running the analysis builds today.
_NOW: Mapping[CallCoverage, str] = MappingProxyType({
    CallCoverage.EXACT: "an edge wherever the language's own rules name the function, or its candidates",
    CallCoverage.HEURISTIC: "call edges matched by name",
})


def stamp_for(language: str | None) -> str:
    """The stamp a Function of this language is written with: what its analysis builds today."""
    return CALL_COVERAGE.get(language or "", CallCoverage.NOT_BUILT).value


def written_verdict(language: str, stamp: str | None) -> CallCoverage:
    """What a stored function's stamp says its analysis built."""
    if stamp is None:
        return UNSTAMPED_CALL_COVERAGE.get(language, CallCoverage.NOT_BUILT)
    try:
        return CallCoverage(stamp)
    except ValueError:
        return CallCoverage.NOT_BUILT


def call_coverage(
    languages: Iterable[str | None], written: Iterable[tuple[str | None, str | None, int]],
) -> list[dict[str, str]]:
    """One entry per distinct language, sorted: what a missing call edge means in the stored graph.

    `written` is what the project's stored functions say about themselves — (language, stamp,
    functions) rows. A language with no stored function is told what its analysis builds today.
    """
    counted: defaultdict[str, Counter[CallCoverage]] = defaultdict(Counter)
    for language, stamp, functions in written:
        if language and functions > 0:
            counted[language][written_verdict(language, stamp)] += functions

    told: list[dict[str, str]] = []
    for language in sorted({language for language in languages if language}):
        today = CALL_COVERAGE.get(language, CallCoverage.NOT_BUILT)
        verdicts = counted.get(language)
        if not verdicts:
            coverage, note = today, _NOTES[today].format(language=language)
        else:
            coverage = min(verdicts, key=_STRENGTH.index)
            note = _note(language, coverage, today, verdicts)
        told.append({"language": language, "coverage": coverage.value, "note": note})
    return told


def _note(language: str, coverage: CallCoverage, today: CallCoverage, verdicts: Counter[CallCoverage]) -> str:
    if len(verdicts) > 1:
        weak, total = verdicts[coverage], sum(verdicts.values())
        return (
            f"{language}: {weak:,} of {total:,} functions were written by an analysis that "
            f"{_DID[coverage]}, so {_SO_THE_PART[coverage]}; re-run the analysis to read them all the same way."
        )
    if _STRENGTH.index(coverage) < _STRENGTH.index(today):
        return (
            f"{language}: this graph was written by an analysis that {_DID[coverage]}, so "
            f"{_SO_THE_GRAPH[coverage]}; re-run the analysis to build {_NOW[today]}."
        )
    return _NOTES[coverage].format(language=language)
