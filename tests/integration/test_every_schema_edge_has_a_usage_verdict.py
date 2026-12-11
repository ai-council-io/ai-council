"""Every relationship the schema declares is either a usage or says why not — nothing is forgotten.

`find_usages` and `explore_entity`'s dependencies and dependents asked "who uses this?" with five
hand-typed relationship lists, and the lists fell behind the schema: `(Class)-[:MAPS_TO]->(Table)`
reached no reader, so `find_usages(table/owners)` answered 0 on a project whose `Owner` class is
mapped onto that table (2026-09-22, `knowledge/note/e67d557cb6a246c3a6f4e5e94ccff39c`), and
`IMPLEMENTS` was missing beside `INHERITS`.

The expectation is derived, not restated: the relationship types come from the graph schema, the
single source of truth for the Neo4j schema, and the classification from
`graph_service.queries.edges`. A type added to the schema fails here until someone decides it.

## Where this gate runs

The schema used to be `docs/graph-schema.md`. Since 2026-11-18 it lives in the knowledge base as
articles of consecutive sections (index `knowledge/note/1149a495468347efa78da9a106d06e8a`), so this
half of the gate reads it from a live stand's Neo4j through `tracker_from_stand.py` and skips with the
reason on a stand that does not carry the index. The half that needs no schema text — the readers of
usages ask with the whole set — stays in `tests/unit/test_graph_service/`.

    uv run pytest tests/integration/test_every_schema_edge_has_a_usage_verdict.py -q

What this does NOT do: check what the analysis actually WRITES — a producer writing a type the
schema does not declare is invisible to it (that is the schema's drift, not this list's). The schema
text it reads is the schema's own articles, not the entries its pointers name (those hold the node
blocks of moved labels, and edges stay in the articles).
"""

from __future__ import annotations

import functools
import re

from graph_service.queries.edges import NOT_USAGE_EDGE_TYPES, USAGE_EDGE_TYPES

from tests.integration import tracker_from_stand as stand

INDEX = "knowledge/note/1149a495468347efa78da9a106d06e8a"

#: `(Class)-[:MAPS_TO {…}]->(Table)` and its shorthand forms in the document's code blocks.
_DECLARED_EDGE = re.compile(r"\([^()]*\)-\[:([A-Z_]+)[^\]]*\]->\(")


@functools.cache
def _declared() -> frozenset[str]:
    return frozenset(_DECLARED_EDGE.findall(stand.read_tracker(INDEX, "graph schema").text))


def _not_usage() -> list[str]:
    return [edge for group in NOT_USAGE_EDGE_TYPES.values() for edge in group]


def test_the_schema_is_read_rather_than_found_empty() -> None:
    # A parser that finds nothing would pass every check below. Measured 2026-09-22: 57 types.
    declared = _declared()
    assert len(declared) >= 50, sorted(declared)
    assert {"MAPS_TO", "CALLS", "DOCUMENTS", "BRANCHED_FROM"} <= declared


def test_every_declared_relationship_has_a_verdict() -> None:
    undecided = _declared() - set(USAGE_EDGE_TYPES) - set(_not_usage())
    assert not undecided, (
        f"{sorted(undecided)} declared in the graph schema and classified nowhere: decide in "
        "graph_service/queries/edges.py whether each means 'the source uses the target' (then "
        "find_usages and explore_entity show it) or name the reason it does not"
    )


def test_every_verdict_names_a_declared_relationship() -> None:
    # Otherwise the list is satisfied by a misspelling while the real type stays undecided.
    invented = (set(USAGE_EDGE_TYPES) | set(_not_usage())) - _declared()
    assert not invented, f"classified but not in the graph schema: {sorted(invented)}"
