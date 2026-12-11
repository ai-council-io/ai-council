"""Sorting a numeric property without a cast sorts it as text, and nothing reports it.

Node properties cross the gRPC boundary through ``map<string, string>`` (``graph.proto``,
``parser.proto``), so EVERY numeric property is stored as a string no matter what
the graph schema (``knowledge/note/1149a495468347efa78da9a106d06e8a``)
calls it — verified on the live graph: ``valueType(n.start_line)`` is
``STRING NOT NULL``, and so are ``loc``, ``end_line``, ``cyclomatic_complexity`` and eight
more.

``ORDER BY n.start_line`` then sorts lexicographically:

    as text    103, 109, 115, 134, 141, 148, 170, 192, 206, 215
    as number   60,  89,  99, 103, 109, 115, 134, 141, 148, 170

Two live queries did this. ``explore_entity`` listed a class's members in an order that was
not the order of the file; ``find_usages`` did the same AND cut the result with ``LIMIT``,
so usages on lines 60, 89 and 99 fell behind line 215 and were dropped from the answer
entirely. Neither raised, neither logged, and both returned a plausible-looking list.

This is a scanner rather than two assertions on purpose: the trap belongs to the storage,
so it applies to every query written from now on, not to the two that were caught.

It reads SOURCE rather than imported modules. The first version walked
``pkgutil.iter_modules(graph_service.domain.__path__)`` — which is neither recursive nor
aware that Cypher also lives in ``analysis-worker`` (the service that WRITES these
properties) and in ``rag-service``. Neither of those sorts by a numeric property today, so
that was a blind spot rather than a defect; but a gate whose coverage stops short of the
code most likely to regress is the shape this whole exercise is about.
"""

from __future__ import annotations

import re
from pathlib import Path

#: Numeric-by-meaning properties that the graph actually stores as strings. Measured, not
#: taken from the schema document — the schema document is what says they are integers.
_STRING_TYPED_NUMERICS = (
    "start_line",
    "end_line",
    "loc",
    "effective_loc",
    "cyclomatic_complexity",
    "cognitive_complexity",
    "params_count",
    "type_hint_coverage",
    "methods_count",
    "complexity_avg",
    "public_attributes_count",
    "layer_level",
)

#: `ORDER BY` up to whatever ends the clause. `SKIP`/`LIMIT`/`RETURN`/`WITH`/`UNION` all do;
#: so does the end of the string, which is the common case for a constant built by
#: concatenation.
_ORDER_BY = re.compile(
    r"ORDER\s+BY\s+(.*?)(?=\bSKIP\b|\bLIMIT\b|\bRETURN\b|\bWITH\b|\bUNION\b|$)",
    re.IGNORECASE | re.DOTALL,
)

#: `alias.property`, optionally already wrapped in a cast. A BARE alias is skipped
#: deliberately: it may carry a cast applied in an earlier `WITH`, and this scanner cannot
#: see through that.
_QUALIFIED = re.compile(
    r"(?:(toInteger|toFloat)\s*\(\s*)?\b\w+\.("
    + "|".join(_STRING_TYPED_NUMERICS)
    + r")\b",
    re.IGNORECASE,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _sources_with_cypher() -> list[Path]:
    """Every Python source in the workspace that contains an ``ORDER BY``."""
    roots = sorted(_REPO_ROOT.glob("services/*/src")) + sorted(
        _REPO_ROOT.glob("packages/*/src")
    )
    return [
        path
        for root in roots
        for path in root.rglob("*.py")
        if "ORDER BY" in path.read_text(encoding="utf-8", errors="replace").upper()
    ]


def test_the_scanner_sees_the_cypher_it_is_meant_to_guard() -> None:
    """A scanner that matches nothing passes forever.

    All night the green checks were the ones hiding things, so this one states its own
    preconditions: the sweep must reach real files with real ORDER BY clauses, and it must
    reach BEYOND graph-service — the first version stopped at `graph_service.domain` and
    would have missed a regression in `analysis-worker`, which writes these very
    properties.
    """
    sources = _sources_with_cypher()
    assert len(sources) >= 10, [str(p) for p in sources]

    services = {p.relative_to(_REPO_ROOT).parts[1] for p in sources}
    assert "graph-service" in services, sorted(services)
    assert "analysis-worker" in services, sorted(services)

    clauses = [c for p in sources for c in _ORDER_BY.findall(p.read_text())]
    assert len(clauses) >= 20, len(clauses)


def test_the_scanner_would_catch_an_uncast_sort() -> None:
    """It must go red on the exact shape it exists to reject — checked here rather than
    assumed, because the two real defects passed every test that existed."""
    offending = _ORDER_BY.search("MATCH (n) RETURN n ORDER BY n.start_line LIMIT 10")
    assert offending is not None
    assert _QUALIFIED.findall(offending.group(1)) == [("", "start_line")]

    fixed = _ORDER_BY.search(
        "MATCH (n) RETURN n ORDER BY toInteger(n.start_line) LIMIT 10"
    )
    assert fixed is not None
    assert _QUALIFIED.findall(fixed.group(1)) == [("toInteger", "start_line")]


def test_no_query_sorts_a_string_typed_number_as_text() -> None:
    offenders: list[str] = []
    for path in _sources_with_cypher():
        text = path.read_text(encoding="utf-8", errors="replace")
        for clause in _ORDER_BY.findall(text):
            for cast, prop in _QUALIFIED.findall(clause):
                if not cast:
                    offenders.append(
                        f"{path.relative_to(_REPO_ROOT)}: ORDER BY … {prop} — wrap it in "
                        f"toInteger(), or the sort is lexicographic and a LIMIT after it "
                        f"drops the wrong rows"
                    )
    assert not offenders, "\n".join(sorted(set(offenders)))
