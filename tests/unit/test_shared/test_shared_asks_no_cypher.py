"""`packages/shared` describes the graph's FORMAT, never queries it (AF-124).

The export projection used to live in `ai_council_shared.export.queries` and run
through graph-service's generic `Query` RPC. It worked, and it cost two things
that only became visible later:

* the knowledge graph's schema was written down in a package that owns no
  storage and cannot ask the graph anything, so the export could only judge a
  branch by whatever the row happened to carry — the moment a rule needed the
  branch graph itself, there was nowhere to go;
* a read that does not go through the domain does not get the domain's rules.
  That is exactly how the export became the one reader in the product that did
  not apply "a draft belongs to its author" (AF-123).

So the invariant is not "this particular Cypher moved" — that would be a fact
about one commit. It is that this package asks the graph nothing at all. The
field registry stays here, because a format contract is read by the renderer,
the parser and the domain alike; the queries live with the data.

Derived rather than listed: the check scans every module under `shared`, so a
future helper that quietly grows a query is caught without anyone remembering
this file exists.
"""

from __future__ import annotations

import pathlib
import re

import ai_council_shared
import pytest

SHARED = pathlib.Path(ai_council_shared.__file__).resolve().parent

#: Clauses that only appear in a query. `MATCH (` and `MERGE (` are the two ways
#: a Cypher statement can begin to touch nodes; the RPC message is how one would
#: be sent from here.
_QUERY_MARKERS = (
    re.compile(r"\bMATCH\s*\("),
    re.compile(r"\bMERGE\s*\("),
    re.compile(r"\bQueryRequest\b"),
)

#: A comment or a docstring may legitimately NAME a query while explaining a
#: decision — the label registry does exactly that. Only code is scanned, so the
#: prose that records why a rule exists is not itself a violation.
_COMMENT = re.compile(r"^\s*#")


def _modules() -> list[pathlib.Path]:
    return sorted(p for p in SHARED.rglob("*.py") if "__pycache__" not in p.parts)


def _code_lines(path: pathlib.Path) -> list[tuple[int, str]]:
    """Lines that are neither comments nor inside a docstring.

    A crude scanner on purpose: it must not need a Python parse to stay honest,
    and the failure mode of being crude here is a false positive that a human
    reads in one glance, not a silent pass.
    """
    lines: list[tuple[int, str]] = []
    in_doc = False
    quote = ""
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw
        if in_doc:
            if quote in line:
                in_doc = False
                line = line.split(quote, 1)[1]
            else:
                continue
        while True:
            opening = min(
                (line.find(q), q) for q in ('"""', "'''") if line.find(q) != -1
            ) if ('"""' in line or "'''" in line) else None
            if opening is None:
                break
            index, mark = opening
            rest = line[index + 3:]
            if mark in rest:
                line = line[:index] + rest.split(mark, 1)[1]
                continue
            line = line[:index]
            in_doc, quote = True, mark
            break
        if _COMMENT.match(line) or not line.strip():
            continue
        lines.append((number, line))
    return lines


def test_the_package_has_modules_to_scan() -> None:
    """Guards the guard: an empty sweep would pass forever."""
    assert len(_modules()) > 20


@pytest.mark.parametrize(
    "module", _modules(), ids=lambda p: str(p.relative_to(SHARED)),
)
def test_no_module_in_shared_queries_the_graph(module: pathlib.Path) -> None:
    offenders = [
        f"{module.relative_to(SHARED)}:{number}: {line.strip()[:80]}"
        for number, line in _code_lines(module)
        for marker in _QUERY_MARKERS
        if marker.search(line)
    ]
    assert not offenders, (
        "shared must not query the graph — the service that owns the data owns "
        "the query, and a read that skips the domain skips the domain's rules "
        "(AF-123/AF-124). Move it to a `graph_service.domain` module and give "
        "it an RPC:\n  " + "\n  ".join(offenders)
    )
