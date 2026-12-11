"""L10 Diagram Generation — language-agnostic.

Generates Mermaid diagrams and Markdown reports from analysis data.
Does NOT create Neo4j nodes — pure transformation layer.

Diagrams:
  - dependency_graph: Mermaid flowchart from L2 DEPENDS_ON edges
  - layer_diagram: Mermaid flowchart from L4 ArchGroup + violation edges
  - class_diagram: Mermaid classDiagram from L3 Class + INHERITS/IMPLEMENTS
  - fitness_dashboard: Markdown table from L9 FitnessFunction nodes
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext


# ---------------------------------------------------------------------------
# Mermaid ID sanitizer
# ---------------------------------------------------------------------------

_INVALID_ID_RE = re.compile(r"[^a-zA-Z0-9_]")


def _mermaid_id(name: str) -> str:
    """Convert a name to a valid Mermaid node ID."""
    return _INVALID_ID_RE.sub("_", name)


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------


def generate_dependency_graph(context: AnalysisContext) -> str:
    """Generate Mermaid flowchart from L2 DEPENDS_ON edges."""
    l2 = context.previous_results.get("L2_dependencies")
    if not l2:
        return ""

    depends_on = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
    if not depends_on:
        return ""

    lines = ["graph LR"]
    seen_nodes: set[str] = set()

    for edge in depends_on:
        _append_dep_edge(edge, lines, seen_nodes)

    return "\n".join(lines)


def _append_dep_edge(edge: EdgeData, lines: list[str], seen_nodes: set[str]) -> None:
    """Append node declarations and edge line for a single DEPENDS_ON edge."""
    src_name = _extract_component_name(edge.source_fqn)
    tgt_name = _extract_component_name(edge.target_fqn)
    src_id = _mermaid_id(src_name)
    tgt_id = _mermaid_id(tgt_name)

    _ensure_node_declared(src_id, src_name, lines, seen_nodes)
    _ensure_node_declared(tgt_id, tgt_name, lines, seen_nodes)

    weight = edge.properties.get("weight", "")
    label = f"|{weight}|" if weight else ""
    lines.append(f"    {src_id} -->{label} {tgt_id}")


def _ensure_node_declared(
    node_id: str, node_name: str, lines: list[str], seen: set[str],
) -> None:
    """Declare a Mermaid node if not already declared."""
    if node_id not in seen:
        lines.append(f"    {node_id}[{node_name}]")
        seen.add(node_id)


# ---------------------------------------------------------------------------
# Layer diagram
# ---------------------------------------------------------------------------


def generate_layer_diagram(context: AnalysisContext) -> str:
    """Generate Mermaid flowchart from L4 ArchGroup + dependency edges."""
    l4 = context.previous_results.get("L4_architecture")
    if not l4:
        return ""

    groups = [n for n in l4.nodes if n.label == "ArchGroup"]
    if not groups:
        return ""

    groups.sort(key=lambda n: n.properties.get("layer_level", 0))
    lines = ["graph TB"]

    _append_layer_nodes(groups, lines)
    allowed = _append_allowed_edges(l4.edges, lines)
    violations = _append_violation_edges(l4.edges, lines)
    _append_violation_styles(allowed, violations, lines)

    return "\n".join(lines)


def _append_layer_nodes(groups: list[NodeData], lines: list[str]) -> None:
    """Append ArchGroup node declarations to Mermaid lines."""
    for g in groups:
        name = g.properties["name"]
        gid = _mermaid_id(name)
        lines.append(f"    {gid}[{name}]")


def _append_allowed_edges(edges: list[EdgeData], lines: list[str]) -> list[EdgeData]:
    """Append ALLOWED_DEPENDENCY edges and return the filtered list."""
    allowed = [e for e in edges if e.edge_type == "ALLOWED_DEPENDENCY"]
    for edge in allowed:
        src_id, tgt_id = _edge_ids(edge)
        lines.append(f"    {src_id} --> {tgt_id}")
    return allowed


def _append_violation_edges(edges: list[EdgeData], lines: list[str]) -> list[EdgeData]:
    """Append VIOLATES_DEPENDENCY edges and return the filtered list."""
    violations = [e for e in edges if e.edge_type == "VIOLATES_DEPENDENCY"]
    for edge in violations:
        src_id, tgt_id = _edge_ids(edge)
        lines.append(f"    {src_id} -.->|VIOLATION| {tgt_id}")
    return violations


def _append_violation_styles(
    allowed: list[EdgeData], violations: list[EdgeData], lines: list[str],
) -> None:
    """Append red link styles for violation edges."""
    if violations:
        indices = ",".join(str(len(allowed) + i) for i in range(len(violations)))
        lines.append(f"    linkStyle {indices} stroke:red")


def _edge_ids(edge: EdgeData) -> tuple[str, str]:
    """Extract Mermaid IDs for source and target of a layer edge."""
    src_name = edge.properties.get("source_name", _extract_component_name(edge.source_fqn))
    tgt_name = edge.properties.get("target_name", _extract_component_name(edge.target_fqn))
    return _mermaid_id(src_name), _mermaid_id(tgt_name)


# ---------------------------------------------------------------------------
# Class diagram
# ---------------------------------------------------------------------------


def generate_class_diagram(context: AnalysisContext) -> str:
    """Generate Mermaid classDiagram from L3 data."""
    l3 = context.previous_results.get("L3_metrics")
    if not l3:
        return ""

    classes = [n for n in l3.nodes if n.label == "Class"]
    if not classes:
        return ""

    lines = ["classDiagram"]
    _append_class_nodes(classes, lines)
    _append_relationship_edges(l3.edges, lines)
    return "\n".join(lines)


def _append_class_nodes(classes: list[NodeData], lines: list[str]) -> None:
    """Append class declarations with stereotypes (interface/abstract)."""
    for cls in classes:
        name = cls.properties.get("name", "Unknown")
        cid = _mermaid_id(name)
        stereotype = _class_stereotype(cls)
        if stereotype:
            lines.append(f"    class {cid} {{")
            lines.append(f"        <<{stereotype}>>")
            lines.append("    }")


def _class_stereotype(cls: NodeData) -> str | None:
    """Return the stereotype string for a class node, or None."""
    if cls.properties.get("is_interface"):
        return "interface"
    if cls.properties.get("is_abstract"):
        return "abstract"
    return None


def _append_relationship_edges(edges: list[EdgeData], lines: list[str]) -> None:
    """Append inheritance and implementation edges to Mermaid lines."""
    for edge in edges:
        if edge.edge_type == "INHERITS":
            parent = _extract_class_name(edge.target_fqn)
            child = _extract_class_name(edge.source_fqn)
            lines.append(f"    {_mermaid_id(parent)} <|-- {_mermaid_id(child)}")
        elif edge.edge_type == "IMPLEMENTS":
            iface = _extract_class_name(edge.target_fqn)
            impl = _extract_class_name(edge.source_fqn)
            lines.append(f"    {_mermaid_id(iface)} <|.. {_mermaid_id(impl)}")


# ---------------------------------------------------------------------------
# Fitness dashboard
# ---------------------------------------------------------------------------

_STATUS_ICONS = {"pass": "✓", "fail": "✗", "warning": "⚠"}


def generate_fitness_dashboard(context: AnalysisContext) -> str:
    """Generate Markdown table from L9 FitnessFunction nodes."""
    l9 = context.previous_results.get("L9_quality")
    if not l9:
        return ""

    ff_nodes = [n for n in l9.nodes if n.label == "FitnessFunction"]
    if not ff_nodes:
        return ""

    _sort_by_status_priority(ff_nodes)
    lines = _build_fitness_table(ff_nodes)
    _append_fitness_summary(ff_nodes, lines)
    return "\n".join(lines)


def _sort_by_status_priority(ff_nodes: list[NodeData]) -> None:
    """Sort fitness function nodes: failures first, then warnings, then passes."""
    priority = {"fail": 0, "warning": 1, "pass": 2}
    ff_nodes.sort(key=lambda n: priority.get(n.properties["status"], 3))


def _build_fitness_table(ff_nodes: list[NodeData]) -> list[str]:
    """Build the Markdown table header and rows for fitness functions."""
    lines = [
        "| Status | Function | Quality Attribute | Threshold | Value | Severity |",
        "|--------|----------|-------------------|-----------|-------|----------|",
    ]
    for n in ff_nodes:
        lines.append(_format_fitness_row(n.properties))
    return lines


def _format_fitness_row(props: dict[str, object]) -> str:
    """Format a single fitness function node as a Markdown table row."""
    icon = _STATUS_ICONS.get(str(props["status"]), "?")
    return (
        f"| {icon} {props['status']} "
        f"| {props['name']} "
        f"| {props['quality_attribute']} "
        f"| {props['threshold']} "
        f"| {props['current_value']} "
        f"| {props['severity']} |"
    )


def _append_fitness_summary(ff_nodes: list[NodeData], lines: list[str]) -> None:
    """Append the pass/total summary line."""
    total = len(ff_nodes)
    passed = sum(1 for n in ff_nodes if n.properties["status"] == "pass")
    lines.append("")
    lines.append(f"**{passed}/{total} passing**")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_component_name(fqn: str) -> str:
    """Extract human-readable component name from FQN."""
    # proj::python_package/src.bookshop.domain → domain
    if "/" in fqn:
        path = fqn.split("/", 1)[-1]
        parts = path.split(".")
        return parts[-1] if parts else path
    return fqn.split(".")[-1]


def _extract_class_name(fqn: str) -> str:
    """Extract class name from FQN."""
    # proj::python_class/src.bookshop.domain.models.User → User
    if "/" in fqn:
        path = fqn.split("/", 1)[-1]
        return path.split(".")[-1]
    return fqn.split(".")[-1]


# ---------------------------------------------------------------------------
# Plugin
# ---------------------------------------------------------------------------


class DiagramPlugin:
    """L10: Generate Mermaid diagrams and Markdown reports.

    Language-agnostic — reads L2, L3, L4, L9 results.
    Outputs diagram strings in metadata, does not create nodes.
    """

    @hookimpl
    def generate_diagrams(self, context: AnalysisContext) -> AnalysisResult:
        diagrams: dict[str, str] = {}

        dep_graph = generate_dependency_graph(context)
        if dep_graph:
            diagrams["dependency_graph"] = dep_graph

        layer = generate_layer_diagram(context)
        if layer:
            diagrams["layer_diagram"] = layer

        class_diag = generate_class_diagram(context)
        if class_diag:
            diagrams["class_diagram"] = class_diag

        fitness = generate_fitness_dashboard(context)
        if fitness:
            diagrams["fitness_dashboard"] = fitness

        return AnalysisResult(
            layer="L10_diagrams",
            language=context.language,
            metadata={
                "diagrams": diagrams,
                "diagram_count": len(diagrams),
                "diagram_types": list(diagrams.keys()),
            },
        )
