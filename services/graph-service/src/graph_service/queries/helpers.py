"""Shared helper functions and Cypher constants for graph-service domain logic."""

from __future__ import annotations

import json
from typing import Any, cast

from ai_council_shared.graph_labels import node_type_expr, project_scope_match

# ---------------------------------------------------------------------------
# Cypher helpers
# ---------------------------------------------------------------------------

# The specific label of a node, never a marker (`Entity`, `CodePackage`, ...). One definition,
# in the shared registry, so the marker list cannot drift from `MARKER_LABELS` and rag-service
# reads types the same way graph-service does.


# Pre-built for common aliases — use in Cypher string interpolation
NT_N = node_type_expr("n")          # for node aliased as 'n'
NT_NODE = node_type_expr("node")    # for node aliased as 'node'
NT_PARENT = node_type_expr("parent")
NT_CHILD = node_type_expr("child")
NT_SRC = node_type_expr("src")
NT_USER = node_type_expr("user")
NT_PKG = node_type_expr("pkg")
NT_C = node_type_expr("c")
NT_A = node_type_expr("a")
NT_B = node_type_expr("b")
NT_P = node_type_expr("p")
NT_DEP = node_type_expr("dep")
NT_TGT = node_type_expr("tgt")


# ---------------------------------------------------------------------------
# Shared Cypher queries (used by multiple domains)
# ---------------------------------------------------------------------------

VIOLATIONS_CYPHER = (
    "MATCH (a:ArchGroup {project_id: $pid})-[v:VIOLATES_DEPENDENCY]->"
    "(b:ArchGroup {project_id: $pid}) "
    "RETURN a.name AS source_group, b.name AS target_group, "
    "a.layer_level AS source_layer, b.layer_level AS target_layer, "
    "v.evidence AS evidence"
)

SMELLS_COUNT_CYPHER = (
    project_scope_match("s", "ArchSmell")
    + "MATCH (s)-[:DETECTED_IN]->(n) "
    "RETURN n.fqn AS fqn, count(s) AS smells_count"
)

BATCH_SMELLS_DETAILS_CYPHER = (
    project_scope_match("s", "ArchSmell")
    + "MATCH (s)-[:DETECTED_IN]->(n) "
    "RETURN n.fqn AS fqn, s.smell_type AS smell_type, "
    "s.severity AS severity, s.description AS description"
)

BATCH_PATTERNS_CYPHER = (
    "MATCH (p:ArchPattern {project_id: $pid})-[:DETECTED_IN]->(n) "
    "RETURN n.fqn AS fqn, p.pattern_type AS pattern_type, "
    "p.confidence AS confidence, p.role AS role"
)


# ---------------------------------------------------------------------------
# Type-safe value converters for Neo4j/Cypher results
# ---------------------------------------------------------------------------


def int_or_none(val: object) -> int | None:
    """Convert a Cypher result value to int, or None if not convertible."""
    if val is None or val == "null" or val == "":
        return None
    try:
        # Cypher result values arrive opaque-typed (object); ``int()``
        # accepts a wide ConvertibleToInt union at runtime — coerce
        # via cast and let try/except catch the actual mismatches.
        return int(cast("Any", val))
    except (TypeError, ValueError):
        return None


def float_or_zero(val: object) -> float:
    """Convert a Cypher result value to float, defaulting to 0.0."""
    if val is None or val == "null" or val == "":
        return 0.0
    try:
        return float(cast("Any", val))
    except (TypeError, ValueError):
        return 0.0


def float_or_none(val: object) -> float | None:
    """Convert a Cypher value to float, preserving ABSENCE as ``None``.

    Separate from :func:`float_or_zero` rather than a change to it: that helper has many callers
    for which zero is the right reading, and widening its return type would push an unwanted
    ``None`` through every one of them.

    Use this wherever zero is itself a verdict. Martin's metrics are the case that forced it —
    `instability = 0` means "maximally stable" and `abstractness = 0` means "fully concrete", so
    collapsing "not computed" into either hands the reader the strongest possible claim about a
    package nobody measured. Measured on this install: 88 % of stored instability zeros were
    nodes with no edges at all.

    Neo4j spells absence three ways here — a missing property, the string ``"null"`` left by a
    stringified ``None``, and an empty string — and all three mean the same thing.
    """
    if val is None or val == "null" or val == "":
        return None
    try:
        return float(cast("Any", val))
    except (TypeError, ValueError):
        return None


def int_or_zero(val: object) -> int:
    """Convert a Cypher result value to int, defaulting to 0."""
    if val is None or val == "null" or val == "":
        return 0
    try:
        return int(cast("Any", val))
    except (TypeError, ValueError):
        return 0


def parse_evidence_list(val: object) -> list[str]:
    """Parse evidence field that may be a list, comma-separated string, or None."""
    if isinstance(val, list):
        return [str(e) for e in val]
    if isinstance(val, str) and val:
        return [e.strip() for e in val.split(",") if e.strip()]
    return []


def parse_json_list(val: object) -> list[object]:
    """Parse a value that may be a list, a JSON string of a list, or None."""
    if isinstance(val, list):
        return val
    if isinstance(val, str) and val:
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return parsed
        except (json.JSONDecodeError, TypeError):
            pass
    return []


def parse_names_json(val: object) -> list[str]:
    """Parse IMPORTS.names field that may be JSON array string or plain string."""
    if val is None or val == "" or val == "null":
        return []
    if isinstance(val, list):
        return [str(v) for v in val]
    s = str(val)
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return [str(v) for v in parsed]
    except (json.JSONDecodeError, TypeError):
        pass
    # Fallback: comma-separated
    return [v.strip() for v in s.split(",") if v.strip()]
