"""Which relationships mean "the source USES the target" — one answer for every reader of usages.

What this does NOT do: decide how a relationship READS. It decides only WHETHER the readers of
usages see it — `find_usages`, and the dependencies and dependents `explore_entity` shows — and it
says nothing to readers with their own question: the knowledge-gap ranking (`knowledge_gaps.py`,
"how much is this entity depended on"), convention binding (`dependency_match`), `find_path`.

Why it exists. Those readers asked one question with five hand-typed relationship lists, written
for code alone. `(Class)-[:MAPS_TO]->(Table)` — every ORM entity and its table, 5 062 edges on the
local stand — reached none of them, so `find_usages(table/owners)` answered 0 while `Owner` carried
`@Table(name = "owners")` in its source (2026-09-22, `knowledge/note/e67d557cb6a246c3a6f4e5e94ccff39c`).
`IMPLEMENTS` was missing beside `INHERITS` — the same relation for an interface — and so were
`USES_TRAIT`, `CALLS_EXTERNAL`, `ROUTES_TO` and the foreign key `REFERENCES`.

Every relationship type the graph schema (`knowledge/note/1149a495468347efa78da9a106d06e8a`)
declares is classified here — a usage, or one of the reasons below why not — and
`tests/integration/test_every_schema_edge_has_a_usage_verdict.py` (it reads the schema from a stand)
fails on a type that is neither. The list cannot silently fall behind the schema again.

`QUERIES` (function → table) is a usage and is listed, although no analysis writes it yet: the read
side is ready for the producer, and the day it exists its edges reach every reader without anyone
remembering this file.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

#: The relationships that mean "the source uses the target", in the direction a usage points.
USAGE_EDGE_TYPES: tuple[str, ...] = (
    "DEPENDS_ON",      # package → package
    "IMPORTS",         # module / package → module / package
    "INHERITS",        # class → base class
    "IMPLEMENTS",      # class → interface / protocol
    "USES_TRAIT",      # PHP class → trait
    "USES_TYPE",       # function → class it takes, returns or builds
    "CALLS",           # function → function
    "CALLS_EXTERNAL",  # function → outbound endpoint it calls
    "ROUTES_TO",       # outbound endpoint → the inbound endpoint of another service
    "MAPS_TO",         # ORM class → its table
    "QUERIES",         # function → table it reads or writes (declared; no producer yet)
    "REFERENCES",      # table → table its foreign key points at
)

#: `A|B|C`, for a relationship pattern: `(user)-[r:{USAGE_EDGES}]->(n)`.
USAGE_EDGES = "|".join(USAGE_EDGE_TYPES)

#: Every other relationship `knowledge/note/1149a495468347efa78da9a106d06e8a` declares, by the reason it is NOT a usage.
NOT_USAGE_EDGE_TYPES: Mapping[str, frozenset[str]] = MappingProxyType({
    "structure: where a thing lives or what it is made of": frozenset({
        "CONTAINS", "DEFINES", "HAS_METHOD", "HAS_COLUMN", "MAPPED_TO", "INCLUDES",
        # A handler IS the endpoint's implementation, the way a file defines a class.
        "EXPOSES",
    }),
    "architecture and domain model: a grouping or a verdict, not a call or a reference": frozenset({
        "BELONGS_TO", "ALLOWED_DEPENDENCY", "VIOLATES_DEPENDENCY", "CONTEXT_MAP",
        "HAS_ROOT", "HAS_ENTITY", "HAS_VALUE_OBJECT", "IMPLEMENTS_PATTERN",
        "DRIVES", "SATISFIED_BY", "AFFECTS", "ADDRESSES", "MONITORS", "VALIDATES", "TESTS",
        "HAS", "HAS_ASSESSMENT",
    }),
    "points from the event to the code — the opposite way to a usage": frozenset({
        "PUBLISHED_BY", "CONSUMED_BY",
    }),
    "a finding or a measurement ABOUT an entity": frozenset({
        "DETECTED_IN", "VIOLATES", "REPORTED_BY", "MEASURED_ON",
    }),
    "change statistics: files edited together, not files that need each other": frozenset({
        "COUPLED_WITH",
    }),
    "the stack a project declares, not code": frozenset({"USES_TECHNOLOGY"}),
    "knowledge and conventions — governed, served by their own readers (ADR-078)": frozenset({
        "APPLIES_TO", "DOCUMENTS", "TOUCHED", "CONTRADICTS", "CHOSE", "REJECTED",
        "DISTILLED_FROM", "ANCHORED_IN", "PROMOTED_FROM",
        # A line's text of an entry, pointing at the entry it is a revision of (ADR-233, BR-D4).
        "REVISION_OF",
        # The claims knowledge review holds beside an entry (ADR-195): an entry's position, the line it
        # is the position on, and the positions it replaces or contradicts.
        "HAS_CLAIM", "CLAIMED_ON", "SUPERSEDES", "DISPUTES",
    }),
    "tickets": frozenset({"MENTIONS", "RELATES_TO"}),
    # FORKED_AT: where a branch left each ancestor, the cutoff of what it reads of it (ADR-233, BR-3.2).
    "branch bookkeeping": frozenset({"BRANCHED_FROM", "MERGED_INTO", "FORKED_AT"}),
    # A review request and the second opinion set beside its first (KC-2.6, ADR-195): bookkeeping of the
    # review queue, between nodes that are not code.
    "knowledge review bookkeeping": frozenset({"COMPARED", "PAIR_SCANNED"}),
    "the history of an edge, not an edge": frozenset({"VERSIONED_EDGE"}),
})
