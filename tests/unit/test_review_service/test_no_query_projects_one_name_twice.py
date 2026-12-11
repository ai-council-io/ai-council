"""Neo4j refuses a RETURN that names one column twice, and nothing here saw it.

2026-09-02, live stand. `READ_REVIEW_STATE` carried
`s.rules_entity_unreachable AS rules_entity_unreachable` on two consecutive
lines. Neo4j answered

    Multiple result columns with the same name are not supported
    (line 20, column 8)

so `GET .../review-state` returned 200 with `coverage: null` and the syntax
error verbatim in `unavailable_reason` — every open line of development showing
a refusal instead of a review. The read side's own gate behaved exactly as
designed (it refuses what it cannot see rather than dropping a column), which is
why the failure was legible at all; what was missing is anything that could see
it BEFORE a person did.

## Why the existing tests could not

Every test of this reader drives a fake graph client, and a fake does not parse
Cypher — it returns whatever rows the author put in it. So the query text is the
one part of this service that no in-process test reads, and a duplicated
projection is invisible to all of them by construction. That is the fixture rule
this repository already writes down: an assertion has to land on what the store
is ASKED for, not on what a stand-in hands back.

## What is derived, and what is asserted

The population is every module-level string constant in `services/**/src` and
`packages/**/src` that looks like a Cypher read — not a list of query names,
which the same person who duplicated a line would forget the same line from.
`WITH` is checked beside `RETURN`: Cypher refuses a repeated alias in both, and
a `WITH` is where several of these queries do their real projecting.

The floor and the named control are separate jobs. The floor separates "found
nothing" from "found something"; the control below re-introduces the exact
defect in memory and requires the checker to catch it, so a walk that silently
stopped parsing reports itself instead of reporting a clean repository.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: Where Cypher constants live. Both trees, because a query is a query wherever
#: it is stored, and scoping this to review-service would leave the next service
#: to rediscover the same refusal on its own stand.
_SOURCE_GLOBS = ("services/*/src/**/*.py", "packages/*/src/**/*.py")

#: The clause keywords that END a projection. `RETURN` and `WITH` are in the
#: list too: a query has several of each, and each one's aliases are their own
#: namespace.
_TERMINATOR = re.compile(
    r"\b(ORDER\s+BY|LIMIT|SKIP|UNION|RETURN|MATCH|WHERE|WITH|CALL|MERGE|CREATE"
    r"|SET|DETACH|DELETE|UNWIND|FOREACH|ON\s+CREATE|ON\s+MATCH)\b",
    re.I,
)
_PROJECTING = re.compile(r"\b(RETURN|WITH)\b", re.I)
_READS = re.compile(r"\bRETURN\b", re.I)
_CYPHERISH = re.compile(r"\b(MATCH|MERGE|UNWIND|CALL)\b", re.I)
_ALIAS = re.compile(r"\bAS\s+([`\w]+)\s*$", re.I)

#: Well under the 184 measured on 2026-09-02: its job is to catch a walk that
#: found NOTHING — a moved package, a renamed tree — not to police the count.
_MIN_QUERIES = 100

#: The known-answer row. Asserted to be in the population BEFORE any verdict is
#: read off it, because this is the query that actually broke.
_CONTROL_QUERY = ("review_service/graph_reader.py", "READ_REVIEW_STATE")
_CONTROL_ALIAS = "rules_entity_unreachable"


def _without_comments(cypher: str) -> str:
    return "\n".join(re.sub(r"//.*$", "", line) for line in cypher.splitlines())


def _top_level_items(clause: str) -> list[str]:
    """Split on commas that are not inside `()`, `[]`, `{}` or a string.

    `coalesce(s.selected, '')` is one projection with a comma in it, so a naive
    `split(",")` would invent columns named `'')` and then find them unique.
    """
    items: list[str] = []
    current: list[str] = []
    depth = 0
    quote = ""
    for char in clause:
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            items.append("".join(current))
            current = []
            continue
        current.append(char)
    if "".join(current).strip():
        items.append("".join(current))
    return items


def projected_names(cypher: str) -> list[tuple[str, list[str]]]:
    """Every projecting clause of one query, as (keyword, column names)."""
    text = _without_comments(cypher)
    clauses: list[tuple[str, list[str]]] = []
    for match in _PROJECTING.finditer(text):
        rest = text[match.end() :]
        stop = _TERMINATOR.search(rest)
        body = rest[: stop.start()] if stop else rest
        names: list[str] = []
        for item in _top_level_items(body):
            stripped = item.strip()
            if not stripped or stripped == "*":
                continue
            alias = _ALIAS.search(stripped)
            names.append((alias.group(1) if alias else stripped).strip("`"))
        clauses.append((match.group(1).upper(), names))
    return clauses


def _queries() -> list[tuple[str, str, int, str]]:
    """(relative path, constant name, line, query text) for every Cypher read."""
    found: list[tuple[str, str, int, str]] = []
    for glob in _SOURCE_GLOBS:
        for path in sorted(REPO_ROOT.glob(glob)):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:  # pragma: no cover - a broken file is not our subject
                continue
            for node in tree.body:
                if not isinstance(node, ast.Assign | ast.AnnAssign):
                    continue
                value = node.value
                if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                    continue
                text = value.value
                if not _READS.search(text) or not _CYPHERISH.search(text):
                    continue
                targets = (
                    [node.target] if isinstance(node, ast.AnnAssign) else node.targets
                )
                for target in targets:
                    if isinstance(target, ast.Name):
                        found.append((
                            str(path.relative_to(REPO_ROOT)), target.id, node.lineno, text,
                        ))
    return found


def _duplicates(names: list[str]) -> list[str]:
    return sorted({name for name in names if names.count(name) > 1})


def test_the_walk_finds_the_query_that_actually_broke() -> None:
    """The control, and it runs first because every count below leans on it."""
    queries = _queries()
    suffix, constant = _CONTROL_QUERY
    control = [q for q in queries if q[0].endswith(suffix) and q[1] == constant]

    assert control, (
        f"the walk over {_SOURCE_GLOBS} did not find {constant} in {suffix} — the "
        "query whose duplicated column took the whole review read down. Its "
        "silence about every other query therefore says nothing; fix the "
        "extractor before reading any verdict below"
    )
    returned = [names for keyword, names in projected_names(control[0][3]) if keyword == "RETURN"]
    assert returned and _CONTROL_ALIAS in returned[-1], (
        f"{constant} was found but its RETURN clause did not parse into columns "
        f"containing {_CONTROL_ALIAS!r} — the clause splitter is the broken part"
    )
    assert len(queries) >= _MIN_QUERIES, (
        f"the walk found {len(queries)} Cypher constants against 184 measured on "
        "2026-09-02. This is the degenerate case — a walk that found almost "
        "nothing — and NOT the completeness check; the sweep below is"
    )


def test_a_duplicated_column_is_caught_when_it_is_put_back() -> None:
    """Break it on purpose: without this, a green sweep is measuring nothing.

    The mutation is the defect verbatim — the last projection repeated — applied
    in memory to the real query text rather than to a fixture written for the
    occasion.
    """
    suffix, constant = _CONTROL_QUERY
    (query,) = [q for q in _queries() if q[0].endswith(suffix) and q[1] == constant]

    mutated = query[3].replace(
        f"       s.{_CONTROL_ALIAS} AS {_CONTROL_ALIAS}\n",
        f"       s.{_CONTROL_ALIAS} AS {_CONTROL_ALIAS},\n"
        f"       s.{_CONTROL_ALIAS} AS {_CONTROL_ALIAS}\n",
    )
    assert mutated != query[3], (
        "the mutation did not apply — the projection was reformatted, so this "
        "test has been asserting over an unchanged query"
    )

    caught = [
        _duplicates(names) for _, names in projected_names(mutated)
    ]
    assert [_CONTROL_ALIAS] in caught, (
        "the checker did not flag a column projected twice, which is precisely "
        "what Neo4j refuses — so its silence on the real queries is worthless"
    )


@pytest.mark.parametrize(
    ("path", "constant", "line", "cypher"),
    [pytest.param(*q, id=f"{q[1]}") for q in _queries()],
)
def test_no_query_projects_one_name_twice(
    path: str, constant: str, line: int, cypher: str,
) -> None:
    """Neo4j rejects the whole statement, so this is never a cosmetic defect."""
    for keyword, names in projected_names(cypher):
        dupes = _duplicates(names)
        assert not dupes, (
            f"{path}:{line} {constant} projects {dupes} twice in one {keyword} "
            "clause. Neo4j refuses the statement outright — "
            "Neo.ClientError.Statement.SyntaxError, 'Multiple result columns "
            "with the same name are not supported' — so every caller of this "
            "query gets a refusal, not a missing column."
        )
