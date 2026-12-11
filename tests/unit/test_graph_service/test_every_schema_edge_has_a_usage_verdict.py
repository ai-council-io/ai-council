"""Every relationship the schema declares is either a usage or says why not — nothing is forgotten.

`find_usages` and `explore_entity`'s dependencies and dependents asked "who uses this?" with five
hand-typed relationship lists, and the lists fell behind the schema: `(Class)-[:MAPS_TO]->(Table)`
reached no reader, so `find_usages(table/owners)` answered 0 on a project whose `Owner` class is
mapped onto that table (2026-09-22, `knowledge/note/e67d557cb6a246c3a6f4e5e94ccff39c`), and
`IMPLEMENTS` was missing beside `INHERITS`.

The relationship types the schema declares are checked against this classification in
`tests/integration/test_every_schema_edge_has_a_usage_verdict.py`: the schema moved into the knowledge
base on 2026-11-18, so that half reads a stand. What stays here needs no schema text: no relationship
has two verdicts, and every reader of usages asks with the whole set.
"""

from __future__ import annotations

import re

from graph_service.domain.entity import ENTITY_DEPENDENTS_CYPHER, ENTITY_DEPS_CYPHER
from graph_service.domain.search import USAGES_CYPHER
from graph_service.queries.edges import NOT_USAGE_EDGE_TYPES, USAGE_EDGE_TYPES

#: A relationship-type alternation in a query: `[r:A|B|C]`.
_TYPE_ALTERNATION = re.compile(r"\[\w*:([A-Z_]+(?:\|[A-Z_]+)+)\]")


def _not_usage() -> list[str]:
    return [edge for group in NOT_USAGE_EDGE_TYPES.values() for edge in group]


def test_no_relationship_has_two_verdicts() -> None:
    verdicts = list(USAGE_EDGE_TYPES) + _not_usage()
    twice = sorted({edge for edge in verdicts if verdicts.count(edge) > 1})
    assert not twice, f"classified more than once: {twice}"


def test_the_readers_of_usages_ask_with_the_whole_set() -> None:
    # Read off the queries themselves: an alternation of usage types that is not the whole set is
    # a reader that fell behind — the shape of the defect this file exists for.
    wanted = set(USAGE_EDGE_TYPES)
    readers = {
        "USAGES_CYPHER": USAGES_CYPHER,
        "ENTITY_DEPENDENTS_CYPHER": ENTITY_DEPENDENTS_CYPHER,
        "ENTITY_DEPS_CYPHER": ENTITY_DEPS_CYPHER,
    }
    for name, cypher in readers.items():
        asked = [set(group.split("|")) for group in _TYPE_ALTERNATION.findall(cypher)]
        usage_asks = [types for types in asked if types & wanted]
        assert usage_asks, f"{name} asks for no usage relationship at all"
        for types in usage_asks:
            assert types == wanted, (
                f"{name} asks for {sorted(types)}; missing {sorted(wanted - types)}"
            )


def test_a_mapped_table_is_a_usage() -> None:
    # The founding case, stated plainly so the file reads as what it protects.
    assert "MAPS_TO" in USAGE_EDGE_TYPES
    assert "MAPS_TO" in USAGES_CYPHER
