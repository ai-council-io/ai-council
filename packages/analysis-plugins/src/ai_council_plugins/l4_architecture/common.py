"""L4 Architecture Pattern Detection — language-agnostic.

Detects architecture styles (clean, layered, mvc) from L1 structure + L2 dependency data.
Creates ArchGroup nodes, BELONGS_TO, ALLOWED_DEPENDENCY, and VIOLATES_DEPENDENCY edges.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from ai_council_shared.testness import is_test_node

from ai_council_plugins.context import (
    AnalysisResult,
    EdgeData,
    NodeData,
    merged_language_metadata,
)
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.package_trunk import package_trunks

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# Layer classification: keyword → layer level (0 = innermost)
_LAYER_KEYWORDS: dict[str, int] = {
    "domain": 0,
    "model": 0,
    "models": 0,
    "entity": 0,
    "entities": 0,
    "core": 0,
    "application": 1,
    "usecase": 1,
    "usecases": 1,
    "use_case": 1,
    "use_cases": 1,
    "service": 1,
    "services": 1,
    "infrastructure": 2,
    "persistence": 2,
    "adapter": 2,
    "adapters": 2,
    "gateway": 2,
    "api": 3,
    "controller": 3,
    "controllers": 3,
    "presentation": 3,
    "ui": 3,
    "view": 3,
    "views": 3,
    "web": 3,
}

_LAYER_NAMES: dict[int, str] = {
    0: "domain",
    1: "application",
    2: "infrastructure",
    3: "presentation",
}


class ArchitecturePatternPlugin:
    """L4: Detect architecture patterns from L1 structure + L2 dependencies.

    Language-agnostic — works with abstract NodeData/EdgeData from previous layers.

    Creates:
      - ArchGroup nodes per top-level component
      - BELONGS_TO edges (component → ArchGroup)
      - ALLOWED_DEPENDENCY edges (ArchGroup → ArchGroup)
      - VIOLATES_DEPENDENCY edges (component → component)
    """

    @hookimpl
    def detect_architecture_patterns(self, context: AnalysisContext) -> AnalysisResult | None:
        l1 = context.previous_results.get("L1_structure")
        l2 = context.previous_results.get("L2_dependencies")

        if not l1 or not l2:
            return AnalysisResult(
                layer="L4_architecture",
                language=context.language,
                errors=["L1_structure and L2_dependencies results required"],
            )

        components = _extract_components(context, l1, l2)
        if not components:
            return AnalysisResult(
                layer="L4_architecture",
                language=context.language,
                metadata={"architecture_style": "unknown"},
            )

        classified = _classify_components(components)
        dep_edges = _build_component_deps(components, l2)
        style = _detect_style(classified, dep_edges, total_components=len(components))

        nodes, edges = _build_arch_group_nodes_and_edges(context, components, classified, style)
        violations = _build_violation_edges(dep_edges, classified, components)

        if style in ("clean", "layered"):
            edges.extend(_build_allowed_dep_edges(context, classified, components))
        edges.extend(violations)

        return _build_result(context, nodes, edges, style, components, classified, violations)


# ---------------------------------------------------------------------------
# Helpers for detect_architecture_patterns
# ---------------------------------------------------------------------------


def _classify_components(components: dict[str, str]) -> dict[str, int]:
    """Classify each component by architectural layer level."""
    classified: dict[str, int] = {}
    for fqn, name in components.items():
        level = _classify_layer(name)
        if level is not None:
            classified[fqn] = level
    return classified


def _build_arch_group_nodes_and_edges(
    context: AnalysisContext,
    components: dict[str, str],
    classified: dict[str, int],
    style: str,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build ArchGroup nodes and BELONGS_TO edges for each component."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    created_groups: set[str] = set()

    for fqn, name in components.items():
        arch_fqn = f"{context.project_id}::arch_group/{name.lower()}"
        if arch_fqn not in created_groups:
            level = classified.get(fqn)
            nodes.append(_make_arch_group_node(arch_fqn, name, level, style))
            created_groups.add(arch_fqn)
        edges.append(EdgeData(source_fqn=fqn, target_fqn=arch_fqn, edge_type="BELONGS_TO"))

    return nodes, edges


def _make_arch_group_node(arch_fqn: str, name: str, level: int | None, style: str) -> NodeData:
    """Create a single ArchGroup node."""
    group_type = "layer" if level is not None else "module"
    return NodeData(
        fqn=arch_fqn,
        label="ArchGroup",
        properties={
            "name": name,
            "group_type": group_type,
            "layer_name": _LAYER_NAMES.get(level, "unclassified") if level is not None else "unclassified",
            "layer_level": level if level is not None else -1,
            "style": style,
        },
    )


def _build_allowed_dep_edges(
    context: AnalysisContext,
    classified: dict[str, int],
    components: dict[str, str],
) -> list[EdgeData]:
    """Build ALLOWED_DEPENDENCY edges: outer layer may depend on inner."""
    edges: list[EdgeData] = []
    for fqn_a, level_a in classified.items():
        for fqn_b, level_b in classified.items():
            if fqn_a != fqn_b and level_a > level_b:
                edges.append(EdgeData(
                    source_fqn=f"{context.project_id}::arch_group/{components[fqn_a].lower()}",
                    target_fqn=f"{context.project_id}::arch_group/{components[fqn_b].lower()}",
                    edge_type="ALLOWED_DEPENDENCY",
                    properties={"source_layer": level_a, "target_layer": level_b},
                ))
    return edges


def _build_violation_edges(
    dep_edges: set[tuple[str, str]],
    classified: dict[str, int],
    components: dict[str, str],
) -> list[EdgeData]:
    """Build VIOLATES_DEPENDENCY edges: inner layer depends on outer."""
    violations: list[EdgeData] = []
    for src_fqn, tgt_fqn in dep_edges:
        src_level = classified.get(src_fqn)
        tgt_level = classified.get(tgt_fqn)
        if src_level is not None and tgt_level is not None and src_level < tgt_level:
            violations.append(EdgeData(
                source_fqn=src_fqn,
                target_fqn=tgt_fqn,
                edge_type="VIOLATES_DEPENDENCY",
                properties={
                    "source_layer": src_level,
                    "target_layer": tgt_level,
                    "source_name": components[src_fqn],
                    "target_name": components[tgt_fqn],
                },
            ))
    return violations


def _build_result(
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
    style: str,
    components: dict[str, str],
    classified: dict[str, int],
    violations: list[EdgeData],
) -> AnalysisResult:
    """Assemble the final AnalysisResult for L4."""
    return AnalysisResult(
        layer="L4_architecture",
        language=context.language,
        nodes=nodes,
        edges=edges,
        metadata={
            "architecture_style": style,
            "components": dict(components.items()),
            "classified_layers": {
                components[fqn]: _LAYER_NAMES.get(level, "unclassified")
                for fqn, level in classified.items()
            },
            "violation_count": len(violations),
        },
    )


# ---------------------------------------------------------------------------
# Component extraction
# ---------------------------------------------------------------------------


def _extract_components(
    context: AnalysisContext,
    l1: AnalysisResult,
    l2: AnalysisResult,
) -> dict[str, str]:
    """Extract top-level component mapping: FQN → short_name."""
    components: dict[str, str] = {}
    known = {node.fqn: node.properties for node in l1.nodes}

    # Packages / namespaces: children of the package trunk. L4 runs once
    # over MERGED results, whose metadata is language-namespaced on
    # multi-language projects — read through the union helper, never
    # via a direct l1.metadata[key] lookup.
    for key in ("package_fqns", "namespace_fqns"):
        fqn_map = merged_language_metadata(l1, key)
        if fqn_map:
            tests = frozenset(fqn for fqn in fqn_map.values() if is_test_node(fqn, known.get(fqn, {})))
            _extract_from_dotted_hierarchy(fqn_map, components, test_fqns=tests)
            if components:
                return components

    # TypeScript (and fallback): directories directly under src/
    _extract_directory_components(context, l1, l2, components)
    return components


def _extract_directory_components(
    context: AnalysisContext,
    l1: AnalysisResult,
    l2: AnalysisResult,
    components: dict[str, str],
) -> None:
    """Extract components from L1 Directory nodes and L2 dependency edges."""
    for node in l1.nodes:
        if node.label == "Directory":
            path = node.properties.get("path", "")
            if path.startswith("src/") and "/" not in path[4:]:
                components[f"{context.project_id}::directory/{path}"] = path[4:]

    for edge in l2.edges:
        if edge.edge_type != "DEPENDS_ON":
            continue
        for fqn in (edge.source_fqn, edge.target_fqn):
            if fqn not in components and "::directory/" in fqn:
                path = fqn.split("/", 1)[-1] if "/" in fqn else ""
                if path.startswith("src/") and path.count("/") == 1:
                    components[fqn] = path.split("/")[-1]


def _extract_from_dotted_hierarchy(
    fqn_map: dict[str, str],
    components: dict[str, str],
    *,
    test_fqns: frozenset[str] = frozenset(),
) -> None:
    """Extract top-level components from a dotted hierarchy (packages/namespaces).

    What it does not do: a package outside the trunk — vendored code (`org.jvnet` in Keycloak),
    a root too small to have a trunk — belongs to no component, and test code (`test_fqns`, the
    write path's `is_test_node` rule) is never one. What counts as test code is that rule's reach:
    a test-support module named like production code (`org.keycloak.testsuite`) is not caught.

    Two patterns:
    - **Monorepo** (e.g. ``services/X/src/pkg/``): workspace members as components.
    - **Otherwise**: the children of the package trunk (`package_trunk.package_trunks`) —
      `org.keycloak`'s children, not the shallowest package's. The shallowest package, ties by
      iteration order, was `com` on Keycloak: the parent of a test provider, one group, "acme".
      With several trunks a child name that repeats is prefixed by its trunk (`auth.api`).
    """
    production = {dotted: fqn for dotted, fqn in fqn_map.items() if fqn not in test_fqns}
    if not production:
        return

    # Try monorepo detection first
    monorepo = _extract_monorepo_components(production)
    if monorepo:
        components.update(monorepo)
        return

    children: list[tuple[str, str, str]] = []
    for trunk in package_trunks(production):
        depth = trunk.count(".") + 1
        children += [
            (trunk, dotted, fqn) for dotted, fqn in production.items()
            if dotted.startswith(trunk + ".") and dotted.count(".") == depth
        ]
    names = Counter(dotted.rsplit(".", 1)[-1] for _, dotted, _ in children)
    for trunk, dotted, fqn in children:
        short = dotted.rsplit(".", 1)[-1]
        components[fqn] = short if names[short] == 1 else f"{trunk.rsplit('.', 1)[-1]}.{short}"


def _extract_monorepo_components(
    fqn_map: dict[str, str],
) -> dict[str, str] | None:
    """Detect monorepo pattern and extract workspace member packages.

    Returns mapping FQN -> short_name if monorepo detected, None otherwise.
    Handles standard monorepo (one root per service) and microservice
    sub-package (multiple roots per service) patterns.
    """
    by_prefix = _group_root_packages_by_prefix(fqn_map)
    if len(by_prefix) < 2:
        return None

    total_roots = sum(len(v) for v in by_prefix.values())
    if total_roots > len(by_prefix):
        return _build_microservice_components(by_prefix)

    # Standard monorepo: one root per service — use importable name.
    return {fqn: name for roots in by_prefix.values() for fqn, name in roots}


def _group_root_packages_by_prefix(
    fqn_map: dict[str, str],
) -> dict[str, list[tuple[str, str]]]:
    """Group root packages (importable without dots) by service prefix."""
    by_prefix: dict[str, list[tuple[str, str]]] = {}
    for dotted, fqn in fqn_map.items():
        idx = dotted.rfind(".src.")
        if idx >= 0:
            prefix = dotted[:idx]
            importable = dotted[idx + 5:]
        elif dotted.startswith("src."):
            prefix = ""
            importable = dotted[4:]
        else:
            continue
        if "." not in importable:
            by_prefix.setdefault(prefix, []).append((fqn, importable))
    return by_prefix


def _build_microservice_components(
    by_prefix: dict[str, list[tuple[str, str]]],
) -> dict[str, str]:
    """Build components for microservice sub-package pattern.

    Multiple roots per service — group by service prefix (one ArchGroup per service).
    """
    result: dict[str, str] = {}
    for prefix, roots in by_prefix.items():
        service_name = prefix.rsplit(".", 1)[-1] if prefix else "root"
        for fqn, _importable in roots:
            result[fqn] = service_name
    return result


# ---------------------------------------------------------------------------
# Layer classification
# ---------------------------------------------------------------------------


def _classify_layer(name: str) -> int | None:
    """Classify a component name to a layer level, or None if unrecognized."""
    return _LAYER_KEYWORDS.get(name.lower())


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------


def _build_component_deps(
    components: dict[str, str],
    l2: AnalysisResult,
) -> set[tuple[str, str]]:
    """Build dependency edges between top-level components from L2 DEPENDS_ON."""
    deps: set[tuple[str, str]] = set()
    for edge in l2.edges:
        if edge.edge_type != "DEPENDS_ON":
            continue
        src = _map_to_component(edge.source_fqn, components)
        tgt = _map_to_component(edge.target_fqn, components)
        if src and tgt and src != tgt:
            deps.add((src, tgt))
    return deps


def _map_to_component(fqn: str, components: dict[str, str]) -> str | None:
    """Map a FQN to its top-level component FQN (exact or prefix match)."""
    if fqn in components:
        return fqn
    best: str | None = None
    for comp_fqn in components:
        if (fqn.startswith(comp_fqn + ".") or fqn.startswith(comp_fqn + "/")) and (
            best is None or len(comp_fqn) > len(best)
        ):
            best = comp_fqn
    return best


# ---------------------------------------------------------------------------
# Style detection
# ---------------------------------------------------------------------------


def _detect_style(
    classified: dict[str, int],
    dep_edges: set[tuple[str, str]],
    *,
    total_components: int = 0,
) -> str:
    """Detect architecture style from classified layers and dependency graph."""
    layer_levels = set(classified.values())

    # Clean architecture: 4 distinct layers + domain has no outgoing deps
    if {0, 1, 2, 3}.issubset(layer_levels):
        domain_fqns = {fqn for fqn, level in classified.items() if level == 0}
        domain_has_outgoing = any(src in domain_fqns for src, _ in dep_edges)
        if not domain_has_outgoing:
            return "clean"

    # Layered: 3+ distinct classified layers
    if len(layer_levels) >= 3:
        return "layered"

    if len(layer_levels) >= 2:
        return "layered"

    # Microservices: many components but few/no classified layers
    if total_components >= 4 and len(classified) <= total_components // 2:
        return "microservices"

    return "unclassified"
