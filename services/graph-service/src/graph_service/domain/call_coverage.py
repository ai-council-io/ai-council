"""What a missing call edge means, for the languages an answer shows — the readers' half of ADR-158.

## What it does not do

It does not look at edges. It reports what the project's stored functions say about the analysis
that wrote them — their `call_coverage` stamps — so it is as true as those stamps: a function
written before stamps existed is described by `UNSTAMPED_CALL_COVERAGE`, and a graph rewritten by
hand is not seen at all. It reads every function of the languages it names, which is the cost of
the answer: about 200 ms over Keycloak's 73 818 functions (2026-09-23, cypher-shell `--format
verbose` on `WRITTEN_CYPHER`'s whole-project twin).

## What it does

A reader of CALLS (the graph views, `find_usages`, `find_path`) returns `call_coverage` beside its
answer: one entry per language it shows. Without it an empty neighbourhood reads as "this code
calls nothing" in a language whose analysis builds no call edges at all — which is how Keycloak's
73 818 Java methods looked with 10 CALLS edges between them, all ten of them Python.

Which languages is the caller's choice: the entities it shows, or — for a whole-project view — the
languages of the project's functions, because a language with no call edges puts no node into
that view and would otherwise go unnamed exactly where the note matters. Which verdict is the
graph's: the stamps of the project's functions in that language, never what today's analysis
would build — on the stand rebuilt with the Java resolver, Keycloak's graph still held what the
analysis before it wrote, and the answer said "java: exact" beside zero edges.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.call_coverage import CALL_COVERAGE_PROPERTY, call_coverage

if TYPE_CHECKING:
    from collections.abc import Iterable

    from graph_service.repository import GraphQuery

#: The languages of the named entities; `:Entity` makes the fqn list an index seek (ADR-117).
LANGUAGES_OF_CYPHER = (
    "MATCH (n:Entity {project_id: $pid}) WHERE n.fqn IN $fqns "
    "RETURN DISTINCT n.language AS language"
)

_WRITTEN = f"RETURN f.language AS language, f.{CALL_COVERAGE_PROPERTY} AS stamp, count(*) AS functions"

#: What the project's functions in these languages say about the analysis that wrote them.
WRITTEN_CYPHER = "MATCH (f:Entity {project_id: $pid}) WHERE f:Function AND f.language IN $languages " + _WRITTEN

#: The same, for every language the project's functions are written in.
PROJECT_WRITTEN_CYPHER = "MATCH (f:Entity {project_id: $pid}) WHERE f:Function " + _WRITTEN


async def coverage_of(repo: GraphQuery, project_id: str, fqns: Iterable[str]) -> list[dict[str, str]]:
    """Call coverage for the languages of these entities; empty for entities that are not code."""
    named = list(dict.fromkeys(fqn for fqn in fqns if fqn))
    if not named:
        return []
    rows = await repo.query(LANGUAGES_OF_CYPHER, pid=project_id, fqns=named)
    languages = sorted({language for row in rows if (language := row.get("language"))})
    if not languages:
        return []
    written = await repo.query(WRITTEN_CYPHER, pid=project_id, languages=languages)
    return call_coverage(languages, _written(written))


async def coverage_of_project(repo: GraphQuery, project_id: str) -> list[dict[str, str]]:
    """Call coverage for every language the project's functions are written in."""
    written = _written(await repo.query(PROJECT_WRITTEN_CYPHER, pid=project_id))
    return call_coverage((language for language, _, _ in written), written)


def _written(rows: list[dict[str, Any]]) -> list[tuple[str | None, str | None, int]]:
    return [(row.get("language"), row.get("stamp"), int(row.get("functions") or 0)) for row in rows]
