"""L8 Anti-patterns & Smells Detection — language-agnostic.

Detects architecture smells (cyclic dependencies, god components, etc.)
and code smells (god class, long method, etc.) from L2+L3+L4 data.
All thresholds are configurable via context.config with l8_ prefix.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import TYPE_CHECKING, Any

from ai_council_shared.file_discovery import SmellIgnoreSet, load_smellignore_set
from ai_council_shared.fqn import without_entity_suffix

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData
from ai_council_plugins.graph_analytics import compute_graph_metrics
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.l8_smells.grpc_cycles import grpc_service_dependencies, package_dependencies
from ai_council_plugins.node_identity import readable_names

if TYPE_CHECKING:
    from ai_council_plugins.context import AffectedScope, AnalysisContext

logger = logging.getLogger(__name__)

# Default thresholds (overridable via context.config with l8_ prefix)
_DEFAULTS: dict[str, int | float] = {
    "l8_god_component_ca": 5,
    "l8_hub_like_ca": 3,
    "l8_hub_like_ce": 3,
    "l8_dense_structure_threshold": 0.5,
    "l8_unstable_interface_ca": 3,
    "l8_unstable_interface_instability": 0.5,
    # hub_dependency (betweenness centrality). Distinct from hub_like_dependency
    # (Ca+Ce counts): betweenness finds the chokepoint through which dependency
    # PATHS flow, which raw coupling counts miss.
    "l8_hub_min_nodes": 5,      # skip betweenness on graphs too small to be meaningful
    "l8_hub_abs_floor": 0.02,   # no node is a real chokepoint below this normalized value
    "l8_hub_std_mult": 1.0,     # a hub must exceed mean + N*std (an OUTLIER, not just central)
    "l8_hub_max": 10,           # cap the number of hubs reported
    # scattered_functionality (git co-change spread across modules)
    "l8_scattered_min_dirs": 3,  # coupled to files in >= N other directories
    "l8_god_class_loc": 500,
    "l8_god_class_methods": 20,
    "l8_long_method_loc": 30,
    "l8_long_method_cc": 15,
    "l8_too_many_params": 5,
    "l8_excessive_inheritance_depth": 4,
    "l8_data_class_woc_threshold": 0.33,
    "l8_data_class_few": 3,
    "l8_data_class_many": 7,
    "l8_data_class_high_wmc": 31,
    "l8_data_class_very_high_wmc": 47,
    "l8_large_file_loc": 750,
}


# ---------------------------------------------------------------------------
# Shared helper — creates ArchSmell node + optional DETECTED_IN edge
# ---------------------------------------------------------------------------


_SUBJECT_DIGEST = re.compile(r"@[0-9a-f]{12}$")


def smell_subject_name(smell_fqn: str, smell_type: str) -> str:
    """The readable name `_add_smell` built a finding's FQN from — its inverse, kept beside it.

    A finding carries no `name` property on purpose (a search by name would find the finding
    beside the code it is about), so a reader that must say what a finding names reads it here,
    where the FQN's shape is defined, rather than parsing the shape itself.
    """
    identity = smell_fqn.split(f"::smell/{smell_type}:", 1)[-1]
    return _SUBJECT_DIGEST.sub("", identity)


def _add_smell(
    project_id: str, smell_type: str, entity_id: str,
    category: str, severity: str, description: str,
    nodes: list[NodeData], edges: list[EdgeData],
    target_fqn: str | None = None, *, about: tuple[str, ...] = (), **extra_props: object,
) -> str:
    """Create an ArchSmell node and optionally a DETECTED_IN edge.

    A finding is identified by what it is ABOUT, never by a name alone: the graph merges nodes by
    FQN, and `smell/long_method:configure` was one node for every long `configure` in a project,
    carrying the `loc` and line of whichever was written last (Keycloak: 3 796 long methods behind
    3 212 findings, 33 behind one). What it is about is *about* when the finding concerns more than
    its target — a layer violation is about an edge, and its DETECTED_IN names only the source —
    else the target itself; a cycle is about its members; a finding with neither (a whole-graph
    measure) keeps *entity_id*. The subject enters the FQN as a digest after the readable name, not spelled out:
    knowledge binds by substring of an FQN, and a dotted path inside every smell FQN would bind a
    note about a module to the findings about its functions.

    Returns the smell FQN so callers can add extra edges if needed.
    """
    subjects = about or ((target_fqn,) if target_fqn is not None else ())
    identity = entity_id
    if subjects:
        subject = "->".join(fqn.split("::", 1)[-1] for fqn in subjects)
        identity = f"{entity_id}@{hashlib.sha256(subject.encode()).hexdigest()[:12]}"
    smell_fqn = f"{project_id}::smell/{smell_type}:{identity}"
    props: dict[str, object] = {
        "smell_type": smell_type, "category": category,
        "severity": severity, "description": description,
        # source-first (ADR-040): native smells are findings from the "ai-council"
        # source; the :Finding marker is applied at write time (graph_labels).
        "source": "ai-council",
        **extra_props,
    }
    nodes.append(NodeData(fqn=smell_fqn, label="ArchSmell", properties=props))
    if target_fqn is not None:
        edges.append(EdgeData(
            source_fqn=smell_fqn, target_fqn=target_fqn, edge_type="DETECTED_IN",
        ))
    return smell_fqn


class SmellDetectionPlugin:
    """L8: Detect architecture and code smells from L2+L3+L4 data.

    Architecture smells (from L2):
      - cyclic_dependency: DFS on package dependencies and resolved gRPC service routes
      - god_component: Ca > threshold
      - hub_like_dependency: Ca >= threshold AND Ce >= threshold
      - dense_structure: graph density > threshold
      - unstable_interface: Ca >= threshold AND instability > threshold
      - layer_violation: from L4 VIOLATES_DEPENDENCY edges

    Code smells (from L3):
      - god_class: loc > threshold OR methods_count > threshold
      - long_method: loc > threshold OR cyclomatic_complexity > threshold
      - too_many_parameters: params_count > threshold
      - data_class: Lanza/Marinescu (WOC, NOPA, NOAM, WMC); excludes @dataclass, BaseModel, etc.
      - excessive_inheritance: inheritance depth > threshold
      - large_file: effective_loc > threshold (default 750)
    """

    @hookimpl
    def detect_smells(self, context: AnalysisContext) -> AnalysisResult | None:
        l2 = context.previous_results.get("L2_dependencies")
        if not l2:
            return AnalysisResult(
                layer="L8_smells", language=context.language,
                errors=["L2_dependencies results required"],
            )

        # Two suppression sources, unioned: the ``.smellignore`` files
        # (root-level + per-repo, ADR-046) and the project's
        # ``smell_exclusions`` setting (ADR-035). Repo patterns match
        # repo-relative paths — entity paths in the graph are root-relative
        # with the repo-name prefix.
        smellignore = load_smellignore_set(
            context.project_path, context.smell_exclusions,
        )

        cfg = _build_config(context.config)
        scope = context.affected_scope
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []

        if scope is None or scope.structural_change:
            _detect_architecture_smells(context, l2, cfg, nodes, edges)
            l4 = context.previous_results.get("L4_architecture")
            if l4:
                _detect_layer_violations(context, l4, nodes, edges)

        l3 = context.previous_results.get("L3_metrics")
        if l3:
            src = _filter_l3_to_scope(l3, scope) if scope is not None else l3
            _detect_code_smells(context, src, cfg, nodes, edges)

        if smellignore is not None:
            entity_paths = _build_entity_paths(context.previous_results)
            before_count = len(nodes)
            nodes, edges = _filter_suppressed_smells(
                nodes, edges, smellignore, entity_paths,
            )
            suppressed = before_count - len(nodes)
            if suppressed > 0:
                logger.info(
                    "Suppressed %d smell(s) via .smellignore / project "
                    "smell_exclusions (%d configured pattern(s))",
                    suppressed, len(context.smell_exclusions),
                )

        return AnalysisResult(
            layer="L8_smells", language=context.language,
            nodes=nodes, edges=edges,
            metadata=_build_smell_metadata(nodes, scope is not None),
        )


# ---------------------------------------------------------------------------
# Suppression filtering (.smellignore files + project smell_exclusions setting)
# ---------------------------------------------------------------------------


def _build_entity_paths(previous_results: dict[str, AnalysisResult]) -> dict[str, str]:
    """Build FQN -> file_path mapping from L1/L2/L3 results."""
    paths: dict[str, str] = {}
    for key in ("L1_structure", "L2_dependencies", "L3_metrics"):
        layer = previous_results.get(key)
        if not layer:
            continue
        for node in layer.nodes:
            path = node.properties.get("file_path") or node.properties.get("path")
            if path and isinstance(path, str):
                paths[node.fqn] = path
    return paths


def _filter_suppressed_smells(
    nodes: list[NodeData],
    edges: list[EdgeData],
    smellignore: SmellIgnoreSet,
    entity_paths: dict[str, str],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Remove smell nodes (and their edges) whose paths are suppressed.

    Suppression rules:
      - Code smells: suppressed if the smell's own ``file_path`` property
        matches the spec.
      - Architecture smells (no ``file_path``): suppressed only if **every**
        resolvable DETECTED_IN edge target matches. A cycle that reaches out
        of the excluded tree is a real finding about the rest of the project,
        so one unexcluded participant keeps the smell. A smell whose targets
        resolve to no path at all is kept (we cannot claim it is excluded).
    """
    # Pre-compute smell -> DETECTED_IN target FQNs
    smell_targets: dict[str, list[str]] = {}
    for edge in edges:
        if edge.edge_type == "DETECTED_IN":
            smell_targets.setdefault(edge.source_fqn, []).append(edge.target_fqn)

    suppressed_fqns: set[str] = set()
    for node in nodes:
        file_path = node.properties.get("file_path")
        if isinstance(file_path, str) and file_path:
            # Code smell — check its own file_path
            if smellignore.match_file(file_path):
                suppressed_fqns.add(node.fqn)
        else:
            # Architecture smell — check DETECTED_IN targets
            targets = smell_targets.get(node.fqn, [])
            resolved = [entity_paths[t] for t in targets if t in entity_paths]
            if resolved and all(smellignore.match_file(p) for p in resolved):
                suppressed_fqns.add(node.fqn)

    if not suppressed_fqns:
        return nodes, edges

    kept_nodes = [n for n in nodes if n.fqn not in suppressed_fqns]
    kept_edges = [e for e in edges if e.source_fqn not in suppressed_fqns]
    return kept_nodes, kept_edges


# ---------------------------------------------------------------------------
# Incremental scope filtering
# ---------------------------------------------------------------------------


def _filter_l3_to_scope(
    l3: AnalysisResult,
    scope: AffectedScope,
) -> AnalysisResult:
    """Return a copy of L3 with only nodes/edges for affected entities.

    File nodes are included if their ``path`` matches a changed file path,
    so that large_file smells can be detected during incremental analysis.
    """
    affected = scope.affected_class_fqns | scope.affected_function_fqns
    changed_paths = scope.changed_file_paths
    filtered_nodes = [
        n for n in l3.nodes
        if n.fqn in affected
        or (n.label == "File" and n.properties.get("path") in changed_paths)
    ]
    # Keep edges where at least the source is an affected entity
    filtered_edges = [e for e in l3.edges if e.source_fqn in affected]
    return AnalysisResult(
        layer=l3.layer,
        language=l3.language,
        nodes=filtered_nodes,
        edges=filtered_edges,
        metadata=l3.metadata,
    )


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _build_config(user_config: dict[str, Any]) -> dict[str, int | float]:
    """Merge user config (l8_ prefixed keys) with defaults."""
    cfg = dict(_DEFAULTS)
    for key, default_val in _DEFAULTS.items():
        if key in user_config:
            cfg[key] = type(default_val)(user_config[key])
    return cfg


def _build_smell_metadata(nodes: list[NodeData], incremental: bool) -> dict[str, object]:
    """Build metadata dict with smell counts."""
    return {
        "smell_count": len(nodes),
        "architecture_smell_count": sum(
            1 for n in nodes if n.properties.get("category") == "architecture"
        ),
        "code_smell_count": sum(
            1 for n in nodes if n.properties.get("category") == "code"
        ),
        "incremental": incremental,
    }


# ---------------------------------------------------------------------------
# Architecture smells — coordinator + 5 detectors
# ---------------------------------------------------------------------------


def _detect_architecture_smells(
    context: AnalysisContext,
    l2: AnalysisResult,
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect architecture-level smells from L2 and resolved service routes."""
    adj = package_dependencies(l2)

    # Collect coupling metrics from L2 nodes
    coupling_nodes = [n for n in l2.nodes if "afferent_coupling" in n.properties]

    _detect_cyclic_deps(context, adj, nodes, edges)
    _detect_cyclic_deps(context, grpc_service_dependencies(context), nodes, edges)
    _detect_god_components(context, coupling_nodes, cfg, nodes, edges)
    _detect_hub_like_deps(context, coupling_nodes, cfg, nodes, edges)
    _detect_hub_dependencies(context, l2, cfg, nodes, edges)
    _detect_dense_structure(context, adj, cfg, nodes, edges)
    _detect_unstable_interfaces(context, coupling_nodes, cfg, nodes, edges)
    _detect_scattered_functionality(context, cfg, nodes, edges)


def _dir_of_file_fqn(fqn: str) -> str:
    """Directory of a ``::file/<path>`` FQN (for cross-module co-change checks)."""
    if "::file/" not in fqn:
        return fqn
    path = fqn.split("::file/", 1)[1]
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _detect_scattered_functionality(
    context: AnalysisContext,
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Flag files whose concern is scattered — git-coupled across many modules.

    Reads the git_coupling layer's COUPLED_WITH edges: a file that co-changes
    with files in many OTHER directories (without a direct structural link) is a
    shotgun-surgery hotspot — one logical change forces edits all over the tree.
    """
    git_coupling = context.previous_results.get("git_coupling")
    if git_coupling is None:
        return

    coupled_dirs: dict[str, set[str]] = {}
    for edge in git_coupling.edges:
        if edge.edge_type != "COUPLED_WITH":
            continue
        a, b = edge.source_fqn, edge.target_fqn
        dir_a, dir_b = _dir_of_file_fqn(a), _dir_of_file_fqn(b)
        if dir_a == dir_b:
            continue  # same-module co-change is expected, not a smell
        coupled_dirs.setdefault(a, set()).add(dir_b)
        coupled_dirs.setdefault(b, set()).add(dir_a)

    min_dirs = int(cfg["l8_scattered_min_dirs"])
    for fqn, dirs in coupled_dirs.items():
        if len(dirs) < min_dirs:
            continue
        name = _name_from_fqn(fqn)
        _add_smell(
            context.project_id, "scattered_functionality", name,
            "architecture", "medium",
            f"Scattered functionality: {name} co-changes with files in "
            f"{len(dirs)} other directories without a direct dependency — a "
            "change to its concern forces edits across modules",
            nodes, edges,
            target_fqn=fqn,
            coupled_directories=len(dirs),
        )


def _detect_hub_dependencies(
    context: AnalysisContext,
    l2: AnalysisResult,
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Flag architectural hubs by betweenness centrality (ADR-008, Python-side).

    A hub is a chokepoint through which a large share of dependency paths flow —
    changing it has a wide blast radius. This is a topological signal distinct
    from god_component/hub_like_dependency (which count afferent/efferent edges):
    a node can have modest coupling yet still be the only bridge between clusters.
    """
    deps = [
        (e.source_fqn, e.target_fqn, float(e.properties.get("weight", 1) or 1))
        for e in l2.edges
        if e.edge_type == "DEPENDS_ON"
    ]
    node_fqns = {fqn for src, tgt, _ in deps for fqn in (src, tgt)}
    if len(node_fqns) < int(cfg["l8_hub_min_nodes"]):
        return

    metrics = compute_graph_metrics(deps)
    values = list(metrics.betweenness.values())
    if not values or max(values) < cfg["l8_hub_abs_floor"]:
        return  # a flat graph with no real chokepoint

    # A hub is an OUTLIER, not merely central: flag nodes whose betweenness
    # exceeds mean + N*std. A symmetric graph (e.g. a ring) has std≈0, so the
    # cutoff collapses to the mean and nothing is flagged — as it should be.
    mean = sum(values) / len(values)
    std = (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5
    cutoff = max(mean + cfg["l8_hub_std_mult"] * std, cfg["l8_hub_abs_floor"])
    ranked = sorted(metrics.betweenness.items(), key=lambda kv: kv[1], reverse=True)
    for fqn, bet in ranked[: int(cfg["l8_hub_max"])]:
        if bet <= cutoff:
            break
        name = _name_from_fqn(fqn)
        _add_smell(
            context.project_id, "hub_dependency", name,
            "architecture", "medium",
            f"Architectural hub: {name} lies on {bet:.0%} of dependency paths "
            "(betweenness centrality) — a chokepoint with wide blast radius",
            nodes, edges,
            target_fqn=fqn,
            betweenness=round(bet, 4),
            degree=metrics.degree.get(fqn, 0),
        )


def _detect_cyclic_deps(
    context: AnalysisContext,
    adj: dict[str, set[str]],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect cyclic dependencies with deduplication."""
    raw_cycles = _find_cycles(adj)
    cycles = [c for c in raw_cycles if not _is_parent_child_cycle(c)]
    seen_cycle_keys: set[str] = set()
    for cycle in cycles:
        cycle_key = "->".join(sorted(cycle))
        if cycle_key in seen_cycle_keys:
            continue
        seen_cycle_keys.add(cycle_key)
        cycle_names = [_name_from_fqn(fqn) for fqn in cycle]
        # A cycle is about its members: by names alone, `shop.util <-> shop.model` and
        # `billing.util <-> billing.model` were one finding (keycloak 8, big-crm 25 on 2026-10-06).
        smell_fqn = _add_smell(
            # The names are bounded like a pattern's (`readable_names`); the members are the hash's subject.
            context.project_id, "cyclic_dependency", readable_names(cycle_names),
            "architecture", "high",
            "Cyclic dependency: " + " \u2194 ".join(cycle_names),
            nodes, edges,
            about=tuple(sorted(cycle)),
            cycle=cycle_names,
        )
        for member_fqn in cycle:
            edges.append(EdgeData(
                source_fqn=smell_fqn,
                target_fqn=member_fqn,
                edge_type="DETECTED_IN",
            ))


def _detect_god_components(
    context: AnalysisContext,
    coupling_nodes: list[NodeData],
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect god components (Ca > threshold)."""
    god_ca = int(cfg["l8_god_component_ca"])
    for node in coupling_nodes:
        ca = node.properties.get("afferent_coupling", 0)
        if ca > god_ca:
            name = _name_from_fqn(node.fqn)
            _add_smell(
                context.project_id, "god_component", name,
                "architecture", "high",
                f"God component: {name} (Ca={ca})",
                nodes, edges, target_fqn=node.fqn,
                afferent_coupling=ca,
            )


def _detect_hub_like_deps(
    context: AnalysisContext,
    coupling_nodes: list[NodeData],
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect hub-like dependencies (Ca >= threshold AND Ce >= threshold)."""
    hub_ca = int(cfg["l8_hub_like_ca"])
    hub_ce = int(cfg["l8_hub_like_ce"])
    for node in coupling_nodes:
        ca = node.properties.get("afferent_coupling", 0)
        ce = node.properties.get("efferent_coupling", 0)
        if ca >= hub_ca and ce >= hub_ce:
            name = _name_from_fqn(node.fqn)
            _add_smell(
                context.project_id, "hub_like_dependency", name,
                "architecture", "medium",
                f"Hub-like dependency: {name} (Ca={ca}, Ce={ce})",
                nodes, edges, target_fqn=node.fqn,
                afferent_coupling=ca, efferent_coupling=ce,
            )


def _detect_dense_structure(
    context: AnalysisContext,
    adj: dict[str, set[str]],
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect dense dependency structure (density > threshold)."""
    n_nodes = len(adj)
    n_edges = sum(len(targets) for targets in adj.values())
    max_edges = n_nodes * (n_nodes - 1) if n_nodes > 1 else 1
    density = n_edges / max_edges if max_edges > 0 else 0.0
    threshold = float(cfg["l8_dense_structure_threshold"])
    if density > threshold:
        _add_smell(
            context.project_id, "dense_structure", "graph",
            "architecture", "medium",
            f"Dense dependency structure (density={density:.2f})",
            nodes, edges,
            density=round(density, 3), node_count=n_nodes, edge_count=n_edges,
        )


def _detect_unstable_interfaces(
    context: AnalysisContext,
    coupling_nodes: list[NodeData],
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect unstable interfaces (Ca >= threshold AND instability > threshold)."""
    ui_ca = int(cfg["l8_unstable_interface_ca"])
    ui_instability = float(cfg["l8_unstable_interface_instability"])
    for node in coupling_nodes:
        ca = node.properties.get("afferent_coupling", 0)
        inst = node.properties.get("instability", 0.0)
        if ca >= ui_ca and inst > ui_instability:
            name = _name_from_fqn(node.fqn)
            _add_smell(
                context.project_id, "unstable_interface", name,
                "architecture", "high",
                f"Unstable interface: {name} (Ca={ca}, I={inst})",
                nodes, edges, target_fqn=node.fqn,
                afferent_coupling=ca, instability=inst,
            )


# ---------------------------------------------------------------------------
# Layer violations (from L4)
# ---------------------------------------------------------------------------


def _detect_layer_violations(
    context: AnalysisContext,
    l4: AnalysisResult,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Convert L4 VIOLATES_DEPENDENCY edges to L8 smells."""
    for edge in l4.edges:
        if edge.edge_type != "VIOLATES_DEPENDENCY":
            continue
        src_name = edge.properties.get("source_name", _name_from_fqn(edge.source_fqn))
        tgt_name = edge.properties.get("target_name", _name_from_fqn(edge.target_fqn))
        smell_id = f"{src_name}-{tgt_name}".lower()
        _add_smell(
            context.project_id, "layer_violation", smell_id,
            "architecture", "high",
            f"Layer violation: {src_name} \u2192 {tgt_name}",
            nodes, edges, target_fqn=edge.source_fqn,
            about=(edge.source_fqn, edge.target_fqn),
            source_layer=edge.properties.get("source_layer"),
            target_layer=edge.properties.get("target_layer"),
        )


# ---------------------------------------------------------------------------
# Code smells — coordinator + 5 detectors
# ---------------------------------------------------------------------------


def _build_class_methods_index(
    l3: AnalysisResult,
) -> dict[str, list[NodeData]]:
    """Build class FQN → list[method NodeData] index from L3 HAS_METHOD edges."""
    method_index: dict[str, NodeData] = {
        n.fqn: n for n in l3.nodes if n.label == "Function"
    }
    class_methods: dict[str, list[NodeData]] = {}
    for edge in l3.edges:
        if edge.edge_type == "HAS_METHOD" and edge.target_fqn in method_index:
            class_methods.setdefault(edge.source_fqn, []).append(
                method_index[edge.target_fqn],
            )
    return class_methods


def _detect_class_smells(
    context: AnalysisContext,
    node: NodeData,
    cfg: dict[str, int | float],
    class_methods: dict[str, list[NodeData]],
    inheritance_depths: dict[str, int],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Run all class-level smell detectors on a single Class node."""
    _detect_god_class(
        context, node, int(cfg["l8_god_class_loc"]),
        int(cfg["l8_god_class_methods"]), nodes, edges,
    )
    _detect_data_class(context, node, cfg, class_methods, nodes, edges)
    _detect_excessive_inheritance(context, node, cfg, inheritance_depths, nodes, edges)


def _detect_function_smells(
    context: AnalysisContext,
    node: NodeData,
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Run all function-level smell detectors on a single Function node."""
    _detect_long_method(
        context, node, int(cfg["l8_long_method_loc"]),
        int(cfg["l8_long_method_cc"]), nodes, edges,
    )
    _detect_too_many_params(context, node, int(cfg["l8_too_many_params"]), nodes, edges)


def _detect_code_smells(
    context: AnalysisContext,
    l3: AnalysisResult,
    cfg: dict[str, int | float],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect code-level smells from L3 metrics data."""
    inheritance_depths = _compute_inheritance_depths(l3)
    class_methods = _build_class_methods_index(l3)
    large_file_loc = int(cfg["l8_large_file_loc"])

    for node in l3.nodes:
        if node.label == "Class":
            _detect_class_smells(context, node, cfg, class_methods, inheritance_depths, nodes, edges)
        elif node.label == "Function":
            _detect_function_smells(context, node, cfg, nodes, edges)
        elif node.label == "File":
            _detect_large_file(context, node, large_file_loc, nodes, edges)


def _detect_god_class(
    context: AnalysisContext,
    node: NodeData,
    god_class_loc: int,
    god_class_methods: int,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect god class (loc > threshold OR methods_count > threshold)."""
    props = node.properties
    loc = props.get("loc", 0)
    methods_count = props.get("methods_count", 0)
    if loc <= god_class_loc and methods_count <= god_class_methods:
        return
    reasons = []
    if loc > god_class_loc:
        reasons.append(f"loc={loc}")
    if methods_count > god_class_methods:
        reasons.append(f"methods={methods_count}")
    name = props.get("name", "")
    _add_smell(
        context.project_id, "god_class", name,
        "code", "high",
        f"God class: {name} ({', '.join(reasons)})",
        nodes, edges, target_fqn=node.fqn,
        loc=loc, methods_count=methods_count,
        file_path=props.get("file_path"), start_line=props.get("start_line"),
        entity_fqn=node.fqn,
    )


def _detect_large_file(
    context: AnalysisContext,
    node: NodeData,
    large_file_loc: int,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect large file (effective_loc > threshold)."""
    props = node.properties
    eloc = props.get("effective_loc") or props.get("loc", 0)
    if eloc <= large_file_loc:
        return
    file_path = props.get("path", "")
    _add_smell(
        context.project_id, "large_file",
        str(file_path).replace("/", "_"),
        "code", "medium",
        f"Large file: {file_path} ({eloc} effective LOC, threshold {large_file_loc})",
        nodes, edges, target_fqn=node.fqn,
        effective_loc=eloc, file_path=file_path,
        entity_fqn=node.fqn,
    )


# Dunder methods that don't count as "functional" for WOC computation.
# These are protocol/boilerplate methods, not real class behavior.
_DUNDER_NON_FUNCTIONAL = frozenset({
    "__init__", "__repr__", "__str__", "__eq__", "__ne__", "__hash__",
    "__len__", "__iter__", "__next__", "__getitem__", "__setitem__",
    "__delitem__", "__contains__", "__enter__", "__exit__",
    "__bool__", "__int__", "__float__", "__bytes__",
    "__format__", "__lt__", "__le__", "__gt__", "__ge__",
    "__post_init__", "__init_subclass__", "__class_getitem__",
})

# Base class names that indicate a legitimate data container pattern.
_DATA_CONTAINER_BASES = frozenset({
    "BaseModel", "BaseSettings", "GenericModel",  # Pydantic
    "TypedDict",                                    # typing
    "NamedTuple",                                   # typing / collections
    "Protocol",                                     # typing
    "Message",                                      # betterproto
})

# Class decorator names that indicate a legitimate data container.
_DATA_CONTAINER_DECORATORS = frozenset({
    "dataclass",                                    # stdlib
    "attrs", "attr.s", "attr.attrs", "define",      # attrs
})


def _parse_json_list(value: object) -> list[str]:
    """Safely parse a JSON list from a property value.

    `str(v)` on BOTH branches, and on every member. `json.loads` returns whatever the JSON
    held, and `isinstance(parsed, list)` accepts a list of ANYTHING — ints, dicts, nulls —
    so the annotation was a promise this function did not keep. Nothing downstream re-checks
    and pyright cannot see it: `isinstance(val, list)` narrows `object` to `list[Unknown]`,
    which assigns to `list[str]` legally, and `json.loads` returns `Any`. Executing the two
    spellings side by side is the only instrument that sees it — see
    `tests/unit/test_shared/test_a_json_spelling_of_a_list_yields_the_same_strings.py`.
    """
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return []
        return [str(v) for v in parsed] if isinstance(parsed, list) else []
    if isinstance(value, list):
        return [str(v) for v in value]
    return []


def _is_legitimate_data_container(props: dict[str, object]) -> bool:
    """Return True if the class is a legitimate data-container pattern."""
    decorators = _parse_json_list(props.get("decorators", "[]"))
    base_names = _parse_json_list(props.get("base_names", "[]"))

    if any(d in _DATA_CONTAINER_DECORATORS for d in decorators):
        return True
    return any(b in _DATA_CONTAINER_BASES for b in base_names)


def _compute_woc(
    methods: list[NodeData],
    nopa: int,
) -> float:
    """Compute Weight of Class — ratio of functional public methods to total public interface."""
    public_methods = [
        m for m in methods if not m.properties.get("is_private", True)
    ]
    non_accessor_public = [
        m for m in public_methods
        if not m.properties.get("is_accessor", False)
        and m.properties.get("name", "") not in _DUNDER_NON_FUNCTIONAL
    ]
    total_public_interface = len(public_methods) + nopa
    if total_public_interface == 0:
        return 0.0
    return len(non_accessor_public) / total_public_interface


def _matches_lanza_marinescu(
    woc: float,
    nopa: int,
    noam: int,
    wmc: int,
    cfg: dict[str, int | float],
) -> tuple[bool, str]:
    """Check Lanza/Marinescu data class formula against thresholds.

    Returns (is_data_class, severity).
    """
    if woc >= float(cfg["l8_data_class_woc_threshold"]):
        return False, ""

    public_data = nopa + noam
    condition_many = public_data > int(cfg["l8_data_class_many"]) and wmc < int(cfg["l8_data_class_very_high_wmc"])
    condition_few = public_data > int(cfg["l8_data_class_few"]) and wmc < int(cfg["l8_data_class_high_wmc"])

    if not (condition_few or condition_many):
        return False, ""

    return True, "medium" if condition_many else "low"


def _detect_data_class(
    context: AnalysisContext,
    node: NodeData,
    cfg: dict[str, int | float],
    class_methods: dict[str, list[NodeData]],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect data class using Lanza/Marinescu formula with legitimate pattern exclusions."""
    props = node.properties

    if props.get("is_interface") or props.get("is_enum") or props.get("is_abstract"):
        return
    if _is_legitimate_data_container(props):
        return

    methods = class_methods.get(node.fqn, [])
    nopa = int(props.get("public_attributes_count", 0))
    noam = sum(1 for m in methods if m.properties.get("is_accessor", False))
    wmc = sum(int(m.properties.get("cyclomatic_complexity", 1)) for m in methods)
    woc = _compute_woc(methods, nopa)

    detected, severity = _matches_lanza_marinescu(woc, nopa, noam, wmc, cfg)
    if not detected:
        return

    name = props.get("name", "")
    _add_smell(
        context.project_id, "data_class", name,
        "code", severity,
        f"Data class: {name} (WOC={woc:.2f}, NOPA={nopa}, NOAM={noam}, WMC={wmc})",
        nodes, edges, target_fqn=node.fqn,
        woc=round(woc, 2), nopa=nopa, noam=noam, wmc=wmc,
        file_path=props.get("file_path"), start_line=props.get("start_line"),
        entity_fqn=node.fqn,
    )


def _detect_excessive_inheritance(
    context: AnalysisContext,
    node: NodeData,
    cfg: dict[str, int | float],
    inheritance_depths: dict[str, int],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect excessive inheritance (depth > threshold)."""
    max_depth = int(cfg["l8_excessive_inheritance_depth"])
    depth = inheritance_depths.get(node.fqn, 0)
    if depth <= max_depth:
        return
    props = node.properties
    name = props.get("name", "")
    _add_smell(
        context.project_id, "excessive_inheritance", name,
        "code", "medium",
        f"Excessive inheritance: {name} (depth={depth})",
        nodes, edges, target_fqn=node.fqn,
        inheritance_depth=depth,
        file_path=props.get("file_path"), start_line=props.get("start_line"),
        entity_fqn=node.fqn,
    )


def _detect_long_method(
    context: AnalysisContext,
    node: NodeData,
    long_method_loc: int,
    long_method_cc: int,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect long method (loc > threshold OR cc > threshold)."""
    props = node.properties
    loc = props.get("loc", 0)
    cc = props.get("cyclomatic_complexity", 1)
    if loc <= long_method_loc and cc <= long_method_cc:
        return
    reasons = []
    if loc > long_method_loc:
        reasons.append(f"loc={loc}")
    if cc > long_method_cc:
        reasons.append(f"cc={cc}")
    name = props.get("name", "")
    _add_smell(
        context.project_id, "long_method", name,
        "code", "medium",
        f"Long method: {name} ({', '.join(reasons)})",
        nodes, edges, target_fqn=node.fqn,
        loc=loc, cyclomatic_complexity=cc,
        file_path=props.get("file_path"), start_line=props.get("start_line"),
        entity_fqn=node.fqn,
    )


def _detect_too_many_params(
    context: AnalysisContext,
    node: NodeData,
    too_many_params: int,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Detect too many parameters (params_count > threshold)."""
    props = node.properties
    params = props.get("params_count", 0)
    if params <= too_many_params:
        return
    name = props.get("name", "")
    _add_smell(
        context.project_id, "too_many_parameters", name,
        "code", "medium",
        f"Too many parameters: {name} (params={params})",
        nodes, edges, target_fqn=node.fqn,
        params_count=params,
        file_path=props.get("file_path"), start_line=props.get("start_line"),
        entity_fqn=node.fqn,
    )


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------

_WHITE, _GRAY, _BLACK = 0, 1, 2


def _find_cycles(adj: dict[str, set[str]]) -> list[list[str]]:
    """Find the cycles a depth-first walk closes, one per back edge.

    What it does not find: every elementary cycle. Which cycles a walk closes depends on the
    order it meets nodes and neighbours, so the walk goes in SORTED order — over sets it followed
    string hashing, which changes with every process, and two analyses of one graph reported
    different cycles (Keycloak: 219 and 201 findings under two seeds).
    """
    color: dict[str, int] = {node: _WHITE for node in adj}
    # Ensure all target nodes are in color map
    for targets in list(adj.values()):
        for t in targets:
            if t not in color:
                color[t] = _WHITE
                adj.setdefault(t, set())

    path: list[str] = []
    cycles: list[list[str]] = []

    def dfs(u: str) -> None:
        color[u] = _GRAY
        path.append(u)
        for v in sorted(adj.get(u, ())):
            if color.get(v) == _GRAY:
                idx = path.index(v)
                cycles.append(list(path[idx:]))
            elif color.get(v) == _WHITE:
                dfs(v)
        path.pop()
        color[u] = _BLACK

    for node in sorted(adj):
        if color[node] == _WHITE:
            dfs(node)

    return cycles


# ---------------------------------------------------------------------------
# Inheritance depth
# ---------------------------------------------------------------------------


def _compute_inheritance_depths(l3: AnalysisResult) -> dict[str, int]:
    """Compute max inheritance depth for each class from INHERITS edges."""
    parents: dict[str, list[str]] = {}
    for edge in l3.edges:
        if edge.edge_type == "INHERITS":
            parents.setdefault(edge.source_fqn, []).append(edge.target_fqn)

    depths: dict[str, int] = {}
    computing: set[str] = set()

    def get_depth(fqn: str) -> int:
        if fqn in depths:
            return depths[fqn]
        if fqn in computing:
            return 0  # cycle guard
        if fqn not in parents:
            depths[fqn] = 0
            return 0
        computing.add(fqn)
        max_parent = max(get_depth(p) for p in parents[fqn])
        computing.discard(fqn)
        depths[fqn] = max_parent + 1
        return max_parent + 1

    for fqn in parents:
        get_depth(fqn)

    return depths


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_parent_child_cycle(cycle: list[str]) -> bool:
    """Return True if a cycle is a false positive caused by parent-child.

    In Python packages, a subpackage importing from a parent (or vice versa)
    creates a DEPENDS_ON edge that forms a cycle with the CONTAINS relationship.
    This is normal package structure, not an architectural smell.

    We detect this by extracting the path portion of FQNs and checking if
    one is a prefix of another (e.g. "pkg.foo" is parent of "pkg.foo.bar").
    """
    paths = [_path_from_fqn(fqn) for fqn in cycle if "::directory/" not in fqn]
    for i, p1 in enumerate(paths):
        for j, p2 in enumerate(paths):
            if i != j and (p2.startswith(p1 + ".") or p1.startswith(p2 + ".")):
                return True
    return False


def _path_from_fqn(fqn: str) -> str:
    """Extract the dotted path from a FQN (strips project_id:: and type/ prefix)."""
    if "::" in fqn:
        fqn = fqn.split("::", 1)[1]
    if "/" in fqn:
        fqn = fqn.split("/", 1)[1]
    return fqn


def _name_from_fqn(fqn: str) -> str:
    """Extract a short name from a FQN — the name a person reads, without the suffix that tells an
    overload or a PHP global declaration from others of its name (`ai_council_shared.fqn`)."""
    if "/" in fqn:
        path = fqn.split("/", 1)[-1]
        if "/" in path:
            return path.rsplit("/", 1)[-1]
        return without_entity_suffix(path.rsplit(".", 1)[-1])
    return without_entity_suffix(fqn.rsplit(".", 1)[-1])
