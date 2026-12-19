"""L5 Design Pattern Detection — language-agnostic.

Detects GoF and domain design patterns from L3 class/function nodes and edges.
Creates DetectedPattern nodes + IMPLEMENTS_PATTERN edges.

Detected patterns:
  - repository: Abstract interface + concrete implementation for data access
  - factory: Class with create_*/make_*/build_* methods or *Factory naming
  - strategy: Abstract interface with 2+ concrete implementations
  - observer: Classes with event/handler/listener naming or subscribe/notify methods
  - singleton: Class with static get_instance/getInstance method
  - dependency_injection: Constructor with injected abstract dependencies
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from ai_council_shared.fqn import without_entity_suffix
from ai_council_shared.testness import is_test_fqn, is_test_path

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.node_identity import entity_suffix, readable_names, without_project

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# Default config (overridable via context.config with l5_ prefix)
_DEFAULTS: dict[str, Any] = {
    "l5_confidence_threshold": 0.5,
    "l5_strategy_min_implementations": 2,
}

# Repository method name patterns (case-insensitive)
_REPO_METHOD_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^(find|get|fetch|load|retrieve)", re.IGNORECASE),
    re.compile(r"^(save|store|persist|create|add|insert|put)", re.IGNORECASE),
    re.compile(r"^(delete|remove|destroy|drop)", re.IGNORECASE),
    re.compile(r"^(update|modify|patch)", re.IGNORECASE),
    re.compile(r"^(list|all|count|exists|has)", re.IGNORECASE),
]
_IDENTIFIER_WORDS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+")
_REPO_LOOKUP = re.compile(r"^(?:[Ff]ind|[Ff]etch|[Ll]oad|[Rr]etrieve|[Gg]et(?:By|All|_by|_all))(?=$|[A-Z_])")
_REPO_WRITE = re.compile(r"^(?:[Ss]ave|[Ss]tore|[Pp]ersist|[Ii]nsert|[Dd]elete)(?=$|[A-Z_])")

# Factory method name patterns
_FACTORY_METHOD_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^(create|make|build|new|from)", re.IGNORECASE),
]

# Observer/event naming patterns
_OBSERVER_NAME_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(Event|Listener|Handler|Observer|Subscriber)$"),
    re.compile(r"(EventBus|EventEmitter|Dispatcher|Mediator)$"),
]

# Observer method patterns
_OBSERVER_METHOD_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^(on_|handle_|subscribe|unsubscribe|notify|emit|dispatch|publish)", re.IGNORECASE),
]

# Singleton method patterns
_SINGLETON_METHOD_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^(get_instance|getInstance|instance|shared|default)$", re.IGNORECASE),
]

# Constructor method names across languages
_CONSTRUCTOR_NAMES = frozenset(("__init__", "__construct", "constructor"))

# Strategy naming keywords
_STRATEGY_KEYWORDS = ("strategy", "policy", "handler", "processor")


class DesignPatternPlugin:
    """L5: Detect design patterns from L3 class/function/edge data.

    Language-agnostic — works with abstract NodeData/EdgeData from previous layers.

    Creates:
      - DetectedPattern nodes with type, confidence, evidence
      - IMPLEMENTS_PATTERN edges (Class -> DetectedPattern) with role
    """

    @hookimpl
    def detect_design_patterns(self, context: AnalysisContext) -> AnalysisResult | None:
        l3 = context.previous_results.get("L3_metrics")
        if not l3:
            return AnalysisResult(
                layer="L5_patterns",
                language=context.language,
                errors=["L3_metrics results required"],
            )

        cfg = _build_config(context.config)
        classes = _build_iteration_classes(l3, context)
        lookups = _build_lookups(l3)
        collector = _PatternCollector(test_fqns=_test_class_fqns(classes))

        _run_detectors(context, cfg, classes, lookups, collector)

        return _build_result(context, collector)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _build_config(user_config: dict[str, Any]) -> dict[str, Any]:
    """Merge user config (l5_ prefixed keys) with defaults."""
    cfg = dict(_DEFAULTS)
    for key in _DEFAULTS:
        if key in user_config:
            cfg[key] = user_config[key]
    return cfg


# ---------------------------------------------------------------------------
# Data extraction from L3
# ---------------------------------------------------------------------------


def _build_class_map(l3: AnalysisResult) -> dict[str, NodeData]:
    """Build FQN -> Class node mapping."""
    return {n.fqn: n for n in l3.nodes if n.label == "Class"}


def _build_method_map(l3: AnalysisResult) -> dict[str, list[NodeData]]:
    """Build class_fqn -> list of method nodes from HAS_METHOD edges."""
    class_methods: dict[str, list[NodeData]] = defaultdict(list)
    func_by_fqn = {n.fqn: n for n in l3.nodes if n.label == "Function"}
    for edge in l3.edges:
        if edge.edge_type == "HAS_METHOD" and edge.target_fqn in func_by_fqn:
            class_methods[edge.source_fqn].append(func_by_fqn[edge.target_fqn])
    return dict(class_methods)


def _build_inheritance_map(l3: AnalysisResult) -> dict[str, list[str]]:
    """Build child_fqn -> [parent_fqns] from INHERITS edges."""
    parents: dict[str, list[str]] = defaultdict(list)
    for edge in l3.edges:
        if edge.edge_type == "INHERITS":
            parents[edge.source_fqn].append(edge.target_fqn)
    return dict(parents)


def _build_implementation_map(l3: AnalysisResult) -> dict[str, list[str]]:
    """Build child_fqn -> [interface_fqns] from IMPLEMENTS edges."""
    impls: dict[str, list[str]] = defaultdict(list)
    for edge in l3.edges:
        if edge.edge_type == "IMPLEMENTS":
            impls[edge.source_fqn].append(edge.target_fqn)
    return dict(impls)


def _build_uses_type_map(l3: AnalysisResult) -> dict[str, list[tuple[str, str]]]:
    """Build func_fqn -> [(type_fqn, role)] from USES_TYPE edges."""
    uses: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for edge in l3.edges:
        if edge.edge_type == "USES_TYPE":
            role = edge.properties.get("role", "unknown")
            uses[edge.source_fqn].append((edge.target_fqn, role))
    return dict(uses)


class _Lookups:
    """Pre-built lookup structures from L3 data."""

    __slots__ = ("all_classes", "methods", "inheritance", "implementations", "uses_type")

    def __init__(
        self,
        all_classes: dict[str, NodeData],
        methods: dict[str, list[NodeData]],
        inheritance: dict[str, list[str]],
        implementations: dict[str, list[str]],
        uses_type: dict[str, list[tuple[str, str]]],
    ) -> None:
        self.all_classes = all_classes
        self.methods = methods
        self.inheritance = inheritance
        self.implementations = implementations
        self.uses_type = uses_type


def _build_lookups(l3: AnalysisResult) -> _Lookups:
    """Build all lookup structures from L3 data in one place."""
    return _Lookups(
        all_classes=_build_class_map(l3),
        methods=_build_method_map(l3),
        inheritance=_build_inheritance_map(l3),
        implementations=_build_implementation_map(l3),
        uses_type=_build_uses_type_map(l3),
    )


def _test_class_fqns(classes: dict[str, NodeData]) -> set[str]:
    """FQNs of classes that live in test code (by path or FQN)."""
    return {
        fqn
        for fqn, node in classes.items()
        if is_test_fqn(fqn)
        or is_test_path(str(node.properties.get("file_path") or ""))
    }


def _build_iteration_classes(
    l3: AnalysisResult, context: AnalysisContext,
) -> dict[str, NodeData]:
    """Determine which classes to iterate over, respecting incremental scope."""
    all_classes = _build_class_map(l3)
    scope = context.affected_scope
    if scope is None:
        return all_classes
    return {
        fqn: node for fqn, node in all_classes.items()
        if fqn in scope.affected_class_fqns
    }


# ---------------------------------------------------------------------------
# Pattern collector (replaces mutable list + dict arguments)
# ---------------------------------------------------------------------------


class _PatternCollector:
    """Accumulates detected pattern nodes and edges."""

    __slots__ = ("nodes", "edges", "detected_patterns", "test_fqns")

    def __init__(self, test_fqns: set[str] | None = None) -> None:
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.detected_patterns: dict[str, list[str]] = defaultdict(list)
        # Class FQNs known to live in test code — namespace-style FQNs
        # (C#/C++/PHP) carry no path, so testness comes from the class
        # node's file_path, not from the FQN string (M6).
        self.test_fqns: set[str] = test_fqns or set()

    def has_pattern(self, class_fqn: str, pattern_type: str) -> bool:
        """Check if a class already has a specific pattern detected."""
        return pattern_type in self.detected_patterns.get(class_fqn, [])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_children(
    parent_fqn: str,
    classes: dict[str, NodeData],
    inheritance: dict[str, list[str]],
    implementations: dict[str, list[str]] | None = None,
) -> list[str]:
    """Find all class FQNs that inherit from or implement parent_fqn."""
    children = []
    for child_fqn, parent_fqns in inheritance.items():
        if parent_fqn in parent_fqns and child_fqn in classes:
            children.append(child_fqn)
    if implementations:
        for child_fqn, iface_fqns in implementations.items():
            if parent_fqn in iface_fqns and child_fqn in classes and child_fqn not in children:
                children.append(child_fqn)
    return children


def _name_from_fqn(fqn: str) -> str:
    """Extract short name from a FQN, without the suffix that tells an overload or a PHP global
    declaration from others of its name (`ai_council_shared.fqn`)."""
    if "/" in fqn:
        path = fqn.split("/", 1)[-1]
        return without_entity_suffix(path.rsplit(".", 1)[-1])
    return without_entity_suffix(fqn.rsplit(".", 1)[-1])


def _method_names(methods: dict[str, list[NodeData]], class_fqn: str) -> list[str]:
    """Get method names for a class."""
    return [m.properties.get("name", "") for m in methods.get(class_fqn, [])]


def _is_abstract_or_interface(node: NodeData) -> bool:
    """Check if a class node is abstract or an interface."""
    props = node.properties
    return bool(props.get("is_abstract", False) or props.get("is_interface", False))


def _count_matching_methods(
    method_list: list[str], patterns: list[re.Pattern[str]],
) -> int:
    """Count method names matching any of the given regex patterns."""
    return sum(1 for name in method_list if any(p.search(name) for p in patterns))


def _build_pattern_fqn(
    project_id: str,
    pattern_type: str,
    participant_fqns: list[tuple[str, str]],
) -> str:
    """The FQN of a detected pattern: its participants' names, for a person, and the hash of their FQNs,
    for identity — `pattern/factory:Builder@<hash>`.

    The names alone made `pattern/factory:Builder` one node for 39 builders in Keycloak (2026-10-06).
    The hash is always there, not only when a name is shared: an incremental run reads the affected
    classes only (`_build_iteration_classes`), so it could not tell a shared name from a lone one, and
    would rename the pattern the full run wrote (`ai_council_plugins.node_identity`).
    """
    # The names stop at a budget (`readable_names`): a pattern of hundreds of participants made an fqn
    # the fqn index refused, and the identity is the suffix over all of them anyway.
    pattern_id = readable_names([_name_from_fqn(fqn) for fqn, _ in participant_fqns]) or "unknown"
    subject = "\x1f".join(sorted(without_project(fqn) for fqn, _ in participant_fqns))
    return f"{project_id}::pattern/{pattern_type}:{pattern_id}{entity_suffix(subject)}"


def _add_pattern(
    context: AnalysisContext,
    pattern_type: str,
    level: str,
    confidence: float,
    evidence: dict[str, Any],
    participant_fqns: list[tuple[str, str]],
    nodes: list[NodeData],
    edges: list[EdgeData],
    detected_patterns: dict[str, list[str]],
    test_fqns: set[str] | None = None,
) -> None:
    """Create a DetectedPattern node and IMPLEMENTS_PATTERN edges."""
    pattern_fqn = _build_pattern_fqn(
        context.project_id, pattern_type, participant_fqns,
    )
    properties: dict[str, Any] = {
        "type": pattern_type,
        "level": level,
        "confidence": round(confidence, 2),
        "evidence": json.dumps(evidence),
    }
    # A pattern made up exclusively of test-code participants is test
    # noise (fixtures, Test*-helpers) — mark it so read queries can
    # exclude it from architecture views (M6). Pattern FQNs carry only
    # participant NAMES, so the write-time path/FQN marker cannot see
    # this; the detector, which holds the participant FQNs, can.
    known_test = test_fqns or set()
    if participant_fqns and all(
        is_test_fqn(fqn) or fqn in known_test
        for fqn, _role in participant_fqns
    ):
        properties["is_test"] = True
    nodes.append(NodeData(
        fqn=pattern_fqn,
        label="DetectedPattern",
        properties=properties,
    ))
    _add_pattern_edges(
        pattern_fqn, pattern_type, participant_fqns,
        edges, detected_patterns,
    )


def _add_pattern_edges(
    pattern_fqn: str,
    pattern_type: str,
    participant_fqns: list[tuple[str, str]],
    edges: list[EdgeData],
    detected_patterns: dict[str, list[str]],
) -> None:
    """Create IMPLEMENTS_PATTERN edges for all participants."""
    for class_fqn, role in participant_fqns:
        edges.append(EdgeData(
            source_fqn=class_fqn,
            target_fqn=pattern_fqn,
            edge_type="IMPLEMENTS_PATTERN",
            properties={"role": role},
        ))
        detected_patterns[class_fqn].append(pattern_type)


# ---------------------------------------------------------------------------
# Repository detection
# ---------------------------------------------------------------------------


def _is_repository_name(name: str) -> bool:
    """Recognize Repository or Repo as a word in the class name."""
    return any(word.lower() in {"repository", "repo"} for word in _IDENTIFIER_WORDS.findall(name))


def _has_repository_methods(method_names: list[str]) -> bool:
    return any(_REPO_LOOKUP.match(name) for name in method_names) and any(
        _REPO_WRITE.match(name) for name in method_names
    )


def _count_repo_methods(method_list: list[str]) -> int:
    """Count methods matching repository CRUD patterns."""
    return _count_matching_methods(method_list, _REPO_METHOD_PATTERNS)


def _score_repository(
    name: str,
    mnames: list[str],
    children: list[str],
) -> tuple[float, list[str]]:
    """Calculate confidence score and evidence for the repository pattern."""
    confidence = 0.0
    reasons: list[str] = []
    has_repo_name = _is_repository_name(name)
    repo_method_count = _count_repo_methods(mnames)

    if has_repo_name:
        confidence += 0.5
        reasons.append(f"naming: {name}")
    if repo_method_count >= 2:
        confidence += 0.3
        reasons.append(f"repo_methods: {repo_method_count}")
    if children:
        confidence += 0.2
        reasons.append(f"implementations: {len(children)}")

    return min(confidence, 1.0), reasons


def _build_repo_participants(
    class_fqn: str, children: list[str],
) -> list[tuple[str, str]]:
    """Build participant list for a repository pattern."""
    participants: list[tuple[str, str]] = [(class_fqn, "repository_interface")]
    for child_fqn in children:
        participants.append((child_fqn, "repository_impl"))
    return participants


def _detect_repository(
    context: AnalysisContext,
    classes: dict[str, NodeData],
    lookups: _Lookups,
    threshold: float,
    collector: _PatternCollector,
) -> None:
    """Detect named repositories or infer them from lookup and persistence method names."""
    for class_fqn, class_node in classes.items():
        if not _is_abstract_or_interface(class_node):
            continue
        name = class_node.properties.get("name", "")
        mnames = _method_names(lookups.methods, class_fqn)
        if not _is_repository_name(name) and not _has_repository_methods(mnames):
            continue

        children = _get_children(class_fqn, classes, lookups.inheritance, lookups.implementations)
        confidence, reasons = _score_repository(name, mnames, children)
        if confidence < threshold:
            continue

        _add_pattern(
            context, "repository", "design", confidence,
            {"reasons": reasons, "interface": name},
            _build_repo_participants(class_fqn, children),
            collector.nodes, collector.edges, collector.detected_patterns,
            test_fqns=collector.test_fqns,
        )


# ---------------------------------------------------------------------------
# Factory detection
# ---------------------------------------------------------------------------


def _has_factory_name(name: str) -> bool:
    """Check if class name matches factory or builder naming convention."""
    lower = name.lower()
    return lower.endswith("factory") or lower.endswith("builder")


def _score_factory(
    name: str, mnames: list[str],
) -> tuple[float, list[str]]:
    """Calculate confidence score and evidence for the factory pattern."""
    confidence = 0.0
    reasons: list[str] = []
    factory_method_count = _count_matching_methods(
        mnames, _FACTORY_METHOD_PATTERNS,
    )

    if _has_factory_name(name):
        confidence += 0.5
        reasons.append(f"naming: {name}")
    if factory_method_count >= 1:
        confidence += 0.3 + min(0.2, factory_method_count * 0.1)
        reasons.append(f"factory_methods: {factory_method_count}")

    return min(confidence, 1.0), reasons


def _detect_factory(
    context: AnalysisContext,
    classes: dict[str, NodeData],
    lookups: _Lookups,
    threshold: float,
    collector: _PatternCollector,
) -> None:
    """Detect Factory pattern: class with create/make/build methods or *Factory naming."""
    for class_fqn, class_node in classes.items():
        if collector.has_pattern(class_fqn, "factory"):
            continue

        name = class_node.properties.get("name", "")
        mnames = _method_names(lookups.methods, class_fqn)

        if not _has_factory_name(name) and not _count_matching_methods(mnames, _FACTORY_METHOD_PATTERNS):
            continue

        confidence, reasons = _score_factory(name, mnames)
        if confidence < threshold:
            continue

        _add_pattern(
            context, "factory", "design", confidence,
            {"reasons": reasons, "class": name},
            [(class_fqn, "factory")],
            collector.nodes, collector.edges, collector.detected_patterns,
            test_fqns=collector.test_fqns,
        )


# ---------------------------------------------------------------------------
# Strategy detection
# ---------------------------------------------------------------------------


def _score_strategy(name: str, children_count: int) -> tuple[float, list[str]]:
    """Calculate confidence score and evidence for the strategy pattern."""
    confidence = 0.7
    reasons = [f"abstract: {name}", f"implementations: {children_count}"]

    if any(kw in name.lower() for kw in _STRATEGY_KEYWORDS):
        confidence += 0.2
        reasons.append(f"naming_hint: {name}")

    return min(confidence, 1.0), reasons


def _build_strategy_participants(
    class_fqn: str,
    children: list[str],
    detected_patterns: dict[str, list[str]],
) -> list[tuple[str, str]]:
    """Build participant list excluding children already tagged as repository."""
    participants: list[tuple[str, str]] = [(class_fqn, "strategy_interface")]
    for child_fqn in children:
        if "repository" not in detected_patterns.get(child_fqn, []):
            participants.append((child_fqn, "strategy_impl"))
    return participants


def _is_strategy_candidate(
    class_fqn: str, class_node: NodeData, collector: _PatternCollector,
) -> bool:
    """Check if a class is a valid strategy interface candidate."""
    if collector.has_pattern(class_fqn, "repository"):
        return False
    return _is_abstract_or_interface(class_node)


def _detect_strategy(
    context: AnalysisContext,
    classes: dict[str, NodeData],
    lookups: _Lookups,
    threshold: float,
    min_implementations: int,
    collector: _PatternCollector,
) -> None:
    """Detect Strategy pattern: abstract/interface with 2+ implementations."""
    for class_fqn, class_node in classes.items():
        if not _is_strategy_candidate(class_fqn, class_node, collector):
            continue
        children = _get_children(class_fqn, classes, lookups.inheritance, lookups.implementations)
        if len(children) < min_implementations:
            continue

        name = class_node.properties.get("name", "")
        confidence, reasons = _score_strategy(name, len(children))
        if confidence < threshold:
            continue

        participants = _build_strategy_participants(class_fqn, children, collector.detected_patterns)
        if len(participants) < 2:
            continue

        _add_pattern(
            context, "strategy", "design", confidence,
            {"reasons": reasons, "interface": name},
            participants, collector.nodes, collector.edges, collector.detected_patterns,
            test_fqns=collector.test_fqns,
        )


# ---------------------------------------------------------------------------
# Observer detection
# ---------------------------------------------------------------------------


def _has_observer_name(name: str) -> bool:
    """Check if class name matches observer/event naming patterns."""
    return any(p.search(name) for p in _OBSERVER_NAME_PATTERNS)


def _score_observer(
    name: str, mnames: list[str],
) -> tuple[float, list[str]]:
    """Calculate confidence score and evidence for the observer pattern."""
    confidence = 0.0
    reasons: list[str] = []
    observer_method_count = _count_matching_methods(
        mnames, _OBSERVER_METHOD_PATTERNS,
    )

    if _has_observer_name(name):
        confidence += 0.5
        reasons.append(f"naming: {name}")
    if observer_method_count >= 1:
        confidence += 0.2 + min(0.3, observer_method_count * 0.1)
        reasons.append(f"observer_methods: {observer_method_count}")

    return min(confidence, 1.0), reasons


def _detect_observer(
    context: AnalysisContext,
    classes: dict[str, NodeData],
    lookups: _Lookups,
    threshold: float,
    collector: _PatternCollector,
) -> None:
    """Detect Observer pattern: event/handler/listener naming or subscribe/notify methods."""
    for class_fqn, class_node in classes.items():
        name = class_node.properties.get("name", "")
        mnames = _method_names(lookups.methods, class_fqn)

        if not _has_observer_name(name) and _count_matching_methods(mnames, _OBSERVER_METHOD_PATTERNS) < 2:
            continue

        confidence, reasons = _score_observer(name, mnames)
        if confidence < threshold:
            continue

        role = "event" if name.lower().endswith("event") else "observer"
        _add_pattern(
            context, "observer", "design", confidence,
            {"reasons": reasons, "class": name},
            [(class_fqn, role)],
            collector.nodes, collector.edges, collector.detected_patterns,
            test_fqns=collector.test_fqns,
        )


# ---------------------------------------------------------------------------
# Singleton detection
# ---------------------------------------------------------------------------


def _find_singleton_methods(class_methods: list[NodeData]) -> list[NodeData]:
    """Find static methods matching singleton accessor patterns."""
    return [
        m for m in class_methods
        if m.properties.get("is_static", False)
        and any(p.search(m.properties.get("name", "")) for p in _SINGLETON_METHOD_PATTERNS)
    ]


def _score_singleton(
    name: str, first_method_name: str,
) -> tuple[float, list[str]]:
    """Calculate confidence score and evidence for the singleton pattern."""
    confidence = 0.7
    reasons = [f"static_method: {first_method_name}"]
    if "singleton" in name.lower():
        confidence += 0.2
        reasons.append(f"naming: {name}")
    return min(confidence, 1.0), reasons


def _detect_singleton(
    context: AnalysisContext,
    classes: dict[str, NodeData],
    lookups: _Lookups,
    threshold: float,
    collector: _PatternCollector,
) -> None:
    """Detect Singleton pattern: class with static get_instance/getInstance method."""
    for class_fqn, class_node in classes.items():
        singleton_methods = _find_singleton_methods(lookups.methods.get(class_fqn, []))
        if not singleton_methods:
            continue

        name = class_node.properties.get("name", "")
        first_method = singleton_methods[0].properties.get("name", "")
        confidence, reasons = _score_singleton(name, first_method)
        if confidence < threshold:
            continue

        _add_pattern(
            context, "singleton", "design", confidence,
            {"reasons": reasons, "class": name},
            [(class_fqn, "singleton")],
            collector.nodes, collector.edges, collector.detected_patterns,
            test_fqns=collector.test_fqns,
        )


# ---------------------------------------------------------------------------
# Dependency Injection detection
# ---------------------------------------------------------------------------


def _find_constructor(class_methods: list[NodeData]) -> NodeData | None:
    """Find the constructor method node for a class."""
    for m in class_methods:
        if m.properties.get("name", "") in _CONSTRUCTOR_NAMES:
            return m
    return None


def _find_injected_abstracts(
    constructor_fqn: str,
    uses_type: dict[str, list[tuple[str, str]]],
    all_classes: dict[str, NodeData],
) -> list[str]:
    """Find abstract/interface types injected via constructor parameters."""
    injected: list[str] = []
    for type_fqn, role in uses_type.get(constructor_fqn, []):
        if role != "param":
            continue
        if type_fqn in all_classes and _is_abstract_or_interface(all_classes[type_fqn]):
            injected.append(type_fqn)
    return injected


def _score_di(
    name: str, injected: list[str],
) -> tuple[float, dict[str, Any]]:
    """Calculate confidence and build evidence for dependency injection."""
    confidence = min(0.6 + len(injected) * 0.1, 0.9, 1.0)
    reasons = [
        f"constructor_injection: {len(injected)} abstract deps",
        f"dependencies: {[_name_from_fqn(fqn) for fqn in injected]}",
    ]
    evidence = {"reasons": reasons, "class": name, "dependency_count": len(injected)}
    return confidence, evidence


def _detect_dependency_injection(
    context: AnalysisContext,
    classes: dict[str, NodeData],
    lookups: _Lookups,
    threshold: float,
    collector: _PatternCollector,
) -> None:
    """Detect Dependency Injection: constructor with abstract/interface dependencies."""
    for class_fqn, class_node in classes.items():
        constructor = _find_constructor(lookups.methods.get(class_fqn, []))
        if constructor is None:
            continue

        injected = _find_injected_abstracts(constructor.fqn, lookups.uses_type, lookups.all_classes)
        if not injected:
            continue

        name = class_node.properties.get("name", "")
        confidence, evidence = _score_di(name, injected)
        if confidence < threshold:
            continue

        _add_pattern(
            context, "dependency_injection", "design", confidence,
            evidence, [(class_fqn, "consumer")],
            collector.nodes, collector.edges, collector.detected_patterns,
            test_fqns=collector.test_fqns,
        )


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _run_detectors(
    context: AnalysisContext,
    cfg: dict[str, Any],
    classes: dict[str, NodeData],
    lookups: _Lookups,
    collector: _PatternCollector,
) -> None:
    """Run all pattern detectors sequentially."""
    threshold = float(cfg["l5_confidence_threshold"])

    _detect_repository(context, classes, lookups, threshold, collector)
    _detect_factory(context, classes, lookups, threshold, collector)

    min_impls = int(cfg["l5_strategy_min_implementations"])
    _detect_strategy(context, classes, lookups, threshold, min_impls, collector)

    _detect_observer(context, classes, lookups, threshold, collector)
    _detect_singleton(context, classes, lookups, threshold, collector)
    _detect_dependency_injection(context, classes, lookups, threshold, collector)


def _build_result(
    context: AnalysisContext, collector: _PatternCollector,
) -> AnalysisResult:
    """Build the final AnalysisResult with metadata."""
    pattern_counts: dict[str, int] = defaultdict(int)
    for node in collector.nodes:
        pattern_counts[node.properties["type"]] += 1

    return AnalysisResult(
        layer="L5_patterns",
        language=context.language,
        nodes=collector.nodes,
        edges=collector.edges,
        metadata={
            "pattern_count": len(collector.nodes),
            "pattern_types": dict(pattern_counts),
        },
    )
