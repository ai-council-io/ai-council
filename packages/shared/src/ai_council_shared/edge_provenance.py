"""Edge provenance — how a graph relationship was derived.

Every edge in the knowledge graph is stamped, at write time, with a discrete
provenance tag so both a human analyst (solid vs dashed edge in the UI) and the
LLM agent (an ``[EXTRACTED]`` / ``[INFERRED]`` tag in every rendered edge) can
tell ground truth from a heuristic guess.

This complements the numeric ``confidence`` some edges already carry: confidence
is a per-edge float on a few edge types, provenance is a uniform categorical
label on *all* edges that is legible without knowing each type's confidence
scale.

The mapping is the single source of truth and is applied centrally in
``analysis_worker.storage.edge_row`` — edge-producing plugins do NOT set it
themselves (they may override by putting ``provenance`` in the edge properties).
"""

from __future__ import annotations

from enum import StrEnum


class Provenance(StrEnum):
    """How an edge was derived."""

    EXTRACTED = "EXTRACTED"
    """Structural fact read straight from the AST/source (e.g. an ``import``)."""

    INFERRED = "INFERRED"
    """Heuristic, statistical, or aggregated relation (e.g. git co-change)."""

    AMBIGUOUS = "AMBIGUOUS"
    """Resolved but uncertain — a mid-band confidence or an unresolved symbol."""


# Structural edges lifted directly from the AST / import graph — ground truth.
_EXTRACTED_EDGES: frozenset[str] = frozenset({
    "CONTAINS",
    "MAPPED_TO",
    "HAS_COLUMN",
    "REFERENCES",
    "IMPORTS",
    "DEFINES",
    "HAS_METHOD",
    "INHERITS",
    "IMPLEMENTS",
    "USES_TRAIT",
    "DEPENDS_ON",
})

# Heuristic / statistical / aggregated / membership relations — a derived view,
# not a fact stated verbatim in the source.
_INFERRED_EDGES: frozenset[str] = frozenset({
    "CALLS",
    "USES_TYPE",
    "MAPS_TO",
    "QUERIES",
    "ROUTES_TO",
    "COUPLED_WITH",
    "BELONGS_TO",
    "INCLUDES",
    "ALLOWED_DEPENDENCY",
    "VIOLATES_DEPENDENCY",
    "IMPLEMENTS_PATTERN",
    "DETECTED_IN",
    "VIOLATES",
    "CONTEXT_MAP",
    "HAS_ROOT",
    "HAS_ENTITY",
    "HAS_VALUE_OBJECT",
    "PUBLISHED_BY",
    "CONSUMED_BY",
})

# Confidence bands. An edge carrying a numeric ``confidence`` overrides its
# per-type default: a well-resolved edge is EXTRACTED, a middling one is
# AMBIGUOUS, a weak one is INFERRED.
_HIGH_CONFIDENCE = 0.9
_LOW_CONFIDENCE = 0.5

_VALID = frozenset(p.value for p in Provenance)


def resolve_provenance(
    edge_type: str,
    properties: dict[str, object] | None = None,
) -> str:
    """Return the provenance tag for an edge of ``edge_type``.

    Precedence:
      1. An explicit, valid ``properties["provenance"]`` (a plugin's own call).
      2. A numeric ``properties["confidence"]`` — banded high/mid/low.
      3. The per-``edge_type`` structural-vs-heuristic default.
      4. Unknown edge types are conservatively INFERRED (never claim ground
         truth for a relation we do not recognize).
    """
    props = properties or {}

    explicit = props.get("provenance")
    if isinstance(explicit, str) and explicit in _VALID:
        return explicit

    confidence = props.get("confidence")
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        if confidence >= _HIGH_CONFIDENCE:
            return Provenance.EXTRACTED
        if confidence < _LOW_CONFIDENCE:
            return Provenance.INFERRED
        return Provenance.AMBIGUOUS

    if edge_type in _EXTRACTED_EDGES:
        return Provenance.EXTRACTED
    if edge_type in _INFERRED_EDGES:
        return Provenance.INFERRED
    return Provenance.INFERRED
