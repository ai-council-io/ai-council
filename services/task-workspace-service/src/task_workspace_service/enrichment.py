"""Two-phase enrichment helpers (T-WD-006, ADR-034).

Phase 1 (known paths) hands off to ``graph.GetConventionsForPath`` —
that RPC walks the actual ``APPLIES_TO`` graph and the parent chain.

Phase 2 (unknown paths — untracked or brand-new files the analyzer
hasn't yet ingested) is handled here in-process: for each path we
synthesise candidate FQNs and evaluate convention ``binding_conditions``
against them using the **same** ``normalize_pattern_for_match`` helper
graph-service feeds Cypher.  Without this, the most interesting case
in the workspace flow (a fresh module being born) would silently
report "no applicable conventions".

Only three condition types can be evaluated without graph state:

* ``fqn_match``       — regex against the synthesised FQNs
* ``name_match``      — regex against the file basename
* ``node_type_match`` — set intersection with the labels we anticipate
  for the file's extension (e.g. ``.py`` → ``PythonModule``)

The other types (``has_smell``, ``has_pattern``, ``dependency_match``,
``has_property``) require graph state we don't have for an untracked
path — they're skipped with a debug log.  A convention that depends
on them simply does not match provisionally; it lights up later when
the next analysis pass ingests the file.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ai_council_shared.pattern_matching import normalize_pattern_for_match

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Anticipated node-type table — extension → labels the analyser would
# eventually attach.  Two-level (language-specific + universal File) so
# a convention written either way still fires.
# ---------------------------------------------------------------------------

_NODE_TYPES_BY_EXT: dict[str, list[str]] = {
    ".py": ["PythonModule", "Module", "File"],
    ".php": ["PHPFile", "File"],
    ".ts": ["TypeScriptModule", "Module", "File"],
    ".tsx": ["TypeScriptModule", "Module", "File"],
    ".js": ["JavaScriptModule", "Module", "File"],
    ".jsx": ["JavaScriptModule", "Module", "File"],
    ".go": ["GoFile", "File"],
    ".java": ["JavaClass", "File"],
}


def anticipated_node_types(file_path: str) -> list[str]:
    """Return the labels the analyser is expected to attach to a file.

    Empty extension or unknown extension falls back to ``["File"]`` so
    a convention that matches «any file» still fires.
    """
    lower = file_path.lower()
    for ext, labels in _NODE_TYPES_BY_EXT.items():
        if lower.endswith(ext):
            return list(labels)
    return ["File"]


# ---------------------------------------------------------------------------
# FQN candidate synthesis
# ---------------------------------------------------------------------------

# Stripped extensions that have a meaningful module-name form when
# converted to dotted path.  Anything not on this list still gets a
# ``file/`` candidate but no ``module/`` one.
_DOTTED_MODULE_EXTS = (".py", ".ts", ".tsx", ".js", ".jsx", ".php")


def synthesize_fqn_candidates(project_id: str, file_path: str) -> list[str]:
    """Build the set of FQN strings a convention's regex might target.

    The graph stores FQNs as ``<project_id>::<body>``.  We emit the
    canonical body forms the parser would produce so a convention
    written against either ``file/<path>`` or ``module/<dotted>`` fires
    on the same file.

    Bare-string forms (no ``<project_id>::`` prefix) are NOT emitted —
    convention patterns are wrapped with ``.*`` substring semantics by
    ``normalize_pattern_for_match``, so a pattern like ``foo.bar``
    matches the prefixed form just fine.
    """
    if not file_path:
        return []
    norm = file_path.strip().lstrip("./").lstrip("/").rstrip("/")
    candidates: list[str] = []
    candidates.append(f"{project_id}::file/{norm}")
    lower = norm.lower()
    for ext in _DOTTED_MODULE_EXTS:
        if lower.endswith(ext):
            stripped = norm[: -len(ext)]
            dotted = stripped.replace("/", ".")
            candidates.append(f"{project_id}::module/{dotted}")
            break
    return candidates


def file_basename(file_path: str) -> str:
    """Strip directory + extension to get the candidate ``name`` field.

    Used for ``name_match`` evaluation — the analyser stores ``n.name``
    as the entity's short name (e.g. ``UserService`` for a class,
    ``user_service`` for a Python module).
    """
    leaf = file_path.rsplit("/", 1)[-1]
    if "." in leaf:
        return leaf.rsplit(".", 1)[0]
    return leaf


# ---------------------------------------------------------------------------
# In-process condition evaluator
# ---------------------------------------------------------------------------

# Condition types that REQUIRE graph state — skipped for unknown paths.
_GRAPH_DEPENDENT_TYPES = frozenset({
    "has_smell", "has_pattern", "dependency_match", "has_property",
})


def _evaluate_condition(
    cond: dict[str, Any],
    *,
    fqns: list[str],
    name: str,
    node_types: list[str],
) -> bool | None:
    """Evaluate a single binding condition against synthesised FQN data.

    Returns ``True``/``False`` for evaluable types; returns ``None`` for
    graph-dependent types so the operator-level combiner can decide
    whether the unknown verdict means «skip» (AND) or «still fires»
    (OR).
    """
    cond_type = cond.get("type", "")

    if cond_type == "fqn_match":
        pattern = cond.get("pattern", "")
        normalised = normalize_pattern_for_match(pattern)
        if normalised is None:
            return False
        compiled = re.compile(normalised)
        return any(compiled.fullmatch(fqn) for fqn in fqns)

    if cond_type == "name_match":
        pattern = cond.get("pattern", "")
        # A name carries no ``<project_id>::`` prefix — anchors mean what they say.
        normalised = normalize_pattern_for_match(pattern, target="name")
        if normalised is None:
            return False
        compiled = re.compile(normalised)
        return bool(compiled.fullmatch(name))

    if cond_type == "node_type_match":
        labels = cond.get("labels", [])
        if not labels:
            return False
        return any(label in node_types for label in labels)

    if cond_type in _GRAPH_DEPENDENT_TYPES:
        # Indeterminate — caller decides per the operator.
        logger.debug(
            "Skipping graph-dependent condition %r in unknown-path matcher",
            cond_type,
        )
        return None

    logger.debug("Unknown condition type %r — skipping", cond_type)
    return None


def convention_matches_synthesised(
    binding_conditions: dict[str, Any] | None,
    *,
    fqns: list[str],
    name: str,
    node_types: list[str],
) -> bool:
    """Return True when a convention provisionally applies to this path.

    ``binding_conditions`` is the parsed JSON the convention engine
    stores; ``None`` or empty means «no specific binding» — those are
    project-scope conventions handled separately, not «matches every
    file», so we return False here.

    Operator semantics mirror ``_build_match_cypher`` in graph-service:
    AND = every evaluable condition must match (graph-dependent
    conditions skip without dragging the verdict either way);
    OR = at least one evaluable condition must match.
    """
    if not binding_conditions:
        return False
    conditions = binding_conditions.get("conditions") or []
    if not conditions:
        return False
    operator = binding_conditions.get("operator", "AND").upper()

    verdicts: list[bool] = []
    for cond in conditions:
        result = _evaluate_condition(
            cond, fqns=fqns, name=name, node_types=node_types,
        )
        if result is None:
            # Graph-dependent — skip without affecting the AND/OR aggregate.
            continue
        verdicts.append(result)

    if not verdicts:
        # All conditions were graph-dependent and skipped — provisional
        # verdict cannot be made; treat as "does not apply" to avoid
        # false-positive convention chips on unknown paths.
        return False

    if operator == "OR":
        return any(verdicts)
    return all(verdicts)
