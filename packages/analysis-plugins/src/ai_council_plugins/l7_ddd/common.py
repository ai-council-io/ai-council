"""L7 DDD Analysis — language-agnostic.

Detects DDD strategic and tactical patterns from L1-L4 analysis data.

Strategic:
  - BoundedContext: business domain boundaries (from L4 ArchGroups + L1 structure)
  - Context maps between bounded contexts (shared_kernel, customer_supplier)

Tactical:
  - Aggregate: entity clusters with root identification
  - Entity/ValueObject/DomainEvent classification for domain classes

Detection uses naming conventions, class hierarchies, and dependency
patterns.  Language-agnostic — works with abstract NodeData/EdgeData.

Sources:
  - Eric Evans, "Domain-Driven Design" (2003): Entity, Value Object, Aggregate, Bounded Context
  - Vaughn Vernon, "Implementing Domain-Driven Design" (2013): tactical patterns
  - Context Mapper (contextmapper.org): context map relationship types
  - Enterprise Craftsmanship: entity vs value object heuristics
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from ai_council_shared.fqn import without_entity_suffix

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData
from ai_council_plugins.graph_analytics import compute_graph_metrics
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.node_identity import distinct_names, without_project
from ai_council_plugins.package_trunk import package_trunks, split_at_trunk, which_are_test_code

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# A dependency graph needs at least this many packages before community
# detection produces meaningful subsystems (below it, naming heuristics win).
MIN_PACKAGES_FOR_COMMUNITY = 4

# Below this modularity a partition is not a subsystem structure (Newman & Girvan's rule of thumb).
# Leiden always returns SOME partition; measured 2026-09-23: petclinic 0.03 on 7 packages, the three
# reference bookshops 0.00-0.07, against Keycloak 0.41 and ai_council 0.58.
MIN_MODULARITY = 0.3


# ---------------------------------------------------------------------------
# Classification heuristics
# ---------------------------------------------------------------------------

# Port/contract indicators: abstract/interface classes with these substrings → port
_PORT_INDICATORS = frozenset({
    "repository", "gateway", "port", "adapter", "client",
    "factory", "store", "dao", "provider", "connector",
})

# Domain event naming
_EVENT_SUFFIXES = ("Event", "DomainEvent")

# Value object: well-known domain value types
_VO_NAMES = frozenset({
    "money", "amount", "price", "address", "email", "phone",
    "daterange", "quantity", "currency", "color", "coordinate",
    "coordinates", "point", "range", "duration", "percentage",
})
_VO_SUFFIXES = ("Value", "VO", "ValueObject")

# Structural sub-package names to skip during sub-domain detection
_STRUCTURAL_NAMES = frozenset({
    "model", "models", "port", "ports", "service", "services",
    "event", "events", "value", "values", "factory", "factories",
    "repository", "repositories", "entity", "entities",
    "aggregate", "aggregates", "command", "commands",
    "query", "queries", "exception", "exceptions",
    "specification", "specifications", "vo", "dto",
    "infrastructure", "infra", "persistence", "adapter", "adapters",
})


# ---------------------------------------------------------------------------
# Domain layer helpers
# ---------------------------------------------------------------------------


def _get_domain_group_names(l4: AnalysisResult) -> set[str]:
    """Get lowercase names of domain-layer ArchGroups from L4."""
    names: set[str] = set()
    for node in l4.nodes:
        if node.label == "ArchGroup" and node.properties.get("layer_level") == 0:
            names.add(node.properties["name"].lower())
    return names or {"domain", "model", "core"}


def is_in_domain_layer(fqn: str, domain_names: set[str]) -> bool:
    """Check if a class FQN belongs to a domain-layer component."""
    fqn_lower = fqn.lower()
    for name in domain_names:
        if (
            f".{name}." in fqn_lower
            or f"/{name}." in fqn_lower
            or fqn_lower.startswith(f"{name}.")
        ):
            return True
    return False


def is_port_name(name: str) -> bool:
    """Check if a class name suggests it's a port/contract."""
    name_lower = name.lower()
    return any(indicator in name_lower for indicator in _PORT_INDICATORS)


# ---------------------------------------------------------------------------
# Class classification
# ---------------------------------------------------------------------------


def _has_event_ancestor(cls_fqn: str, l3: AnalysisResult) -> bool:
    """Check if a class inherits from a class with an event suffix."""
    for edge in l3.edges:
        if edge.edge_type in ("INHERITS", "IMPLEMENTS") and edge.source_fqn == cls_fqn:
            parent = without_entity_suffix(edge.target_fqn.rsplit(".", 1)[-1])
            if any(parent.endswith(s) for s in _EVENT_SUFFIXES):
                return True
    return False


def classify_domain_class(cls: NodeData, l3: AnalysisResult) -> str:
    """Classify a domain class.

    Returns one of: entity, value_object, domain_event, domain_service, port.

    Heuristics (in priority order):
      1. Name ends with Event/DomainEvent → domain_event
      2. Inherits from *Event base class → domain_event
      3. Abstract/interface with port-like naming (repository, gateway…) → port
      4. Name is a well-known value type (Money, Address…) or ends with VO → value_object
      5. Name ends with Service/DomainService → domain_service
      6. Default → entity
    """
    name = cls.properties.get("name", "")
    is_abstract = cls.properties.get("is_abstract", False)
    is_interface = cls.properties.get("is_interface", False)

    if any(name.endswith(s) for s in _EVENT_SUFFIXES):
        return "domain_event"
    if _has_event_ancestor(cls.fqn, l3):
        return "domain_event"
    if (is_abstract or is_interface) and is_port_name(name):
        return "port"
    if name.lower() in _VO_NAMES or any(name.endswith(s) for s in _VO_SUFFIXES):
        return "value_object"
    if name.endswith("Service") or name.endswith("DomainService"):
        return "domain_service"
    return "entity"


# ---------------------------------------------------------------------------
# Bounded context detection
# ---------------------------------------------------------------------------


def _fallback_single_context(
    context: AnalysisContext,
    l4: AnalysisResult | None,
) -> list[dict]:
    """Create a single bounded context covering the whole project.

    Named after the package trunk when the project has exactly one (`bookshop` for `src.bookshop`,
    `petclinic` for `org.springframework.samples.petclinic`); the project id otherwise — it was the
    project id always, so every small project's one context read as a UUID.
    """
    structural_fqns: list[str] = []
    if l4:
        structural_fqns = [
            n.fqn
            for n in l4.nodes
            if n.label == "ArchGroup" and n.properties.get("layer_level") == 0
        ]
    name = _trunk_name(context) or context.project_id
    return [
        {
            "name": name,
            "fqn": f"{context.project_id}::bounded_context/{name}",
            "structural_fqns": structural_fqns,
            "detected_by": "naming",
        },
    ]


def detect_bounded_contexts(
    context: AnalysisContext,
    domain_names: set[str],
) -> list[dict]:
    """Detect bounded contexts (de-facto subsystems).

    Strategy 1 (primary): Leiden community detection on the package dependency
        graph — the algorithmic subsystems, which may differ from the declared
        package layout (architecture drift). Requires a usable dependency graph.
    Strategy 2: Sub-domain packages within the domain layer (naming heuristic).
    Strategy 3: Fallback — the whole project is one bounded context.
    """
    l1 = context.previous_results.get("L1_structure")
    l2 = context.previous_results.get("L2_dependencies")
    l4 = context.previous_results.get("L4_architecture")

    communities = _detect_communities_as_contexts(context, l2)
    if communities:
        return communities

    if l1:
        sub_domains = _find_sub_domains(l1, domain_names)
        if sub_domains:
            return [
                {
                    "name": name,
                    "fqn": f"{context.project_id}::bounded_context/{name}",
                    "structural_fqns": [fqn],
                    "detected_by": "naming",
                }
                for name, fqn in sub_domains.items()
            ]

    return _fallback_single_context(context, l4)


def _detect_communities_as_contexts(
    context: AnalysisContext,
    l2: AnalysisResult | None,
) -> list[dict]:
    """Cluster the package dependency graph into subsystems via Leiden (ADR-008).

    What it does not do: it finds no subsystems where the graph has no community structure. Leiden
    always returns a partition — on a small layered app an arbitrary split — so a partition below
    `MIN_MODULARITY` is discarded and the project falls back to one context. Test code (the write
    path's `is_test_node` rule) is in no subsystem: ai_council had one named "Bookshop", made of the
    reference fixtures under tests/.

    Each community becomes a BoundedContext with ``detected_by="community_detection"``
    whose members are the packages in that cluster; cross-community DEPENDS_ON
    edges surface later as context maps (integration points). Names: `_name_subsystems`.
    """
    if l2 is None:
        return []
    endpoints = {
        fqn for e in l2.edges if e.edge_type == "DEPENDS_ON" for fqn in (e.source_fqn, e.target_fqn)
    }
    tests = which_are_test_code(endpoints, l2, context.previous_results.get("L1_structure"))
    deps = [
        (e.source_fqn, e.target_fqn, float(e.properties.get("weight", 1) or 1))
        for e in l2.edges
        if e.edge_type == "DEPENDS_ON" and e.source_fqn not in tests and e.target_fqn not in tests
    ]
    package_fqns = {fqn for src, tgt, _ in deps for fqn in (src, tgt)}
    if len(package_fqns) < MIN_PACKAGES_FOR_COMMUNITY:
        return []

    metrics = compute_graph_metrics(deps)
    if metrics.modularity is None or metrics.modularity < MIN_MODULARITY:
        return []
    groups: dict[int, list[str]] = {}
    for fqn, community_id in metrics.communities.items():
        groups.setdefault(community_id, []).append(fqn)

    ordered = [sorted(groups[community_id]) for community_id in sorted(groups)]
    return [
        {
            "name": name,
            "fqn": f"{context.project_id}::bounded_context/{name}",
            "structural_fqns": members,
            "detected_by": "community_detection",
        }
        for members, name in zip(ordered, _name_subsystems(ordered), strict=True)
    ]


def _package_dotted_name(fqn: str) -> str:
    """Extract the dotted package name from a package FQN (language-agnostic)."""
    if "_package/" in fqn:
        return fqn.split("_package/", 1)[1]
    if "/" in fqn:
        return fqn.rsplit("/", 1)[-1]
    return fqn


def _trunk_name(context: AnalysisContext) -> str | None:
    """The last segment of the project's one package trunk, if it has exactly one."""
    l2 = context.previous_results.get("L2_dependencies")
    if l2 is None:
        return None
    fqns = {n.fqn for n in l2.nodes} | {
        fqn for e in l2.edges if e.edge_type == "DEPENDS_ON" for fqn in (e.source_fqn, e.target_fqn)
    }
    fqns -= which_are_test_code(fqns, l2, context.previous_results.get("L1_structure"))
    trunks = package_trunks(_package_dotted_name(fqn) for fqn in fqns)
    return trunks[0].rsplit(".", 1)[-1] if len(trunks) == 1 else None


def _name_subsystems(groups: list[list[str]]) -> list[str]:
    """One distinguishing name per community, in the order given.

    What it does not do: describe every member. A name says what most members share, or the largest
    one or two parts — Keycloak's `storage+authentication` names 53 of its 206 packages, the rest
    being models, services, protocol and organization, which Leiden holds together because they
    depend on each other more than on anything else. The members are the subsystem; the name is its
    largest part.

    Every member is read BELOW its package trunk — the first segment of a single-rooted project is
    shared by all of it, which is how Keycloak got `org` … `org-10`. A community is named by:

    - the path most of its members share below the trunk, up to two segments (`protocol.saml`,
      `models.jpa`, `services.api-gateway`);
    - the trunk's own name when it IS the trunk (`auth`, `bookshop`);
    - otherwise the part it OWNS most, or two joined by "+" when neither dominates
      (`storage+authentication`) — a part weighs its size times the share of that part of the
      project this community holds, so a community is not named after what its neighbour owns
      (Keycloak: `protocol` beside `protocol+authentication`, where the second held all 25
      `authentication` packages and 28 of 70 `protocol` ones).

    A single name gains "+module" for a module the community holds (nearly) whole that the name
    does not already cover and that is a noticeable part of it — Keycloak's `scim` held all eight
    `operator` packages, the first members a reader saw. The shares (15 % of the community, 90 % of
    the module) are rules of thumb, measured on the stand's projects, not derived.

    A name already taken is extended by the next segment its members share most; a number is the
    last resort.
    """
    dotted_by_fqn = {fqn: _package_dotted_name(fqn) for members in groups for fqn in members}
    trunks = package_trunks(dotted_by_fqn.values())
    trunk_sizes = Counter(
        trunk for trunk, _ in (split_at_trunk(d, trunks) for d in dotted_by_fqn.values()) if trunk
    )
    splits_by_group = [[split_at_trunk(dotted_by_fqn[fqn], trunks) for fqn in members] for members in groups]
    # A part's size across the project, counted over the same paths that vote for names — a community
    # with nothing under a trunk votes with its whole paths, and a part it holds is measured the same way.
    part_totals = Counter(segs[0] for splits in splits_by_group for segs in _voting_paths(splits) if segs)
    taken: Counter[str] = Counter()
    names: list[str] = []
    for splits in splits_by_group:
        name, below = _subsystem_name(splits, trunk_sizes, part_totals)
        if taken[name]:
            depth = name.count(".") + 1
            following = Counter(segs[depth] for segs in below if len(segs) > depth)
            if following:
                name = f"{name}.{_ranked(following)[0][0]}"
        base = name
        if taken[base]:
            name = f"{base}-{taken[base] + 1}"
        taken[base] += 1
        names.append(name)
    return names


def _subsystem_name(
    splits: list[tuple[str | None, list[str]]],
    trunk_sizes: Counter[str],
    part_totals: Counter[str],
) -> tuple[str, list[list[str]]]:
    """(the name of one community, the member paths under it — for extending a taken name).

    Only the project's own packages vote — those under a trunk. A package outside every trunk
    (vendored code, a stray root) carries its whole path, and its first segment is the root the
    trunk hangs from: Keycloak's SSSD federation (two packages) uses vendored D-Bus and PAM (four),
    and together they named the subsystem `org`. A community with nothing under a trunk is named by
    its own paths.
    """
    paths = _voting_paths(splits)
    path: list[str] = []
    pool = paths
    while len(path) < 2:
        level = Counter(segs[len(path)] for segs in pool if len(segs) > len(path))
        if not level:
            break
        segment, count = _ranked(level)[0]
        if count <= len(paths) / 2:
            break
        path.append(segment)
        pool = [segs for segs in pool if len(segs) >= len(path) and segs[len(path) - 1] == segment]
    if path:
        return _with_owned_module(".".join(path), paths, part_totals), pool

    in_trunk = Counter(trunk for trunk, _ in splits if trunk)
    for trunk, count in in_trunk.items():
        if count >= 0.9 * trunk_sizes[trunk]:
            return trunk.rsplit(".", 1)[-1], []
    counts = Counter(segs[0] for segs in paths if segs)
    if not counts:
        trunk = _ranked(in_trunk)[0][0] if in_trunk else "subsystem"
        return trunk.rsplit(".", 1)[-1], []
    owned = {part: n * n / max(part_totals[part], n) for part, n in counts.items()}
    parts = sorted(owned.items(), key=lambda item: (-item[1], item[0]))
    if len(parts) == 1 or parts[0][1] >= 2 * parts[1][1]:
        return _with_owned_module(parts[0][0], paths, part_totals), []
    return f"{parts[0][0]}+{parts[1][0]}", []


#: A module joins a subsystem's name when it is at least this share of the subsystem ...
_OWNED_MODULE_SHARE = 0.15
#: ... and the subsystem holds at least this share of the module.
_OWNED_MODULE_OWNERSHIP = 0.9


def _with_owned_module(name: str, paths: list[list[str]], part_totals: Counter[str]) -> str:
    """*name*, plus "+module" for a module the community holds whole and *name* does not cover.

    A member is covered when it carries the name's last part anywhere in its path: `adapters.saml.*`
    is already SAML. The rest of the name's own first part never qualifies: the community does not
    hold that part whole, since the named members are in it too.
    """
    last = name.rsplit(".", 1)[-1]
    rest = Counter(segs[0] for segs in paths if segs and last not in segs)
    ranked = _ranked(rest)
    if not ranked:
        return name
    part, count = ranked[0]
    held = count / max(part_totals[part], count)
    if count >= _OWNED_MODULE_SHARE * len(paths) and held >= _OWNED_MODULE_OWNERSHIP:
        return f"{name}+{part}"
    return name


def _voting_paths(splits: list[tuple[str | None, list[str]]]) -> list[list[str]]:
    """The member paths that name a community: those under a trunk, or all of them if none is."""
    own = [segs for trunk, segs in splits if trunk is not None]
    return own or [segs for _, segs in splits]


def _ranked(counts: Counter[str]) -> list[tuple[str, int]]:
    """Most common first; ties by name, so a name never depends on iteration order."""
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _find_sub_domains(
    l1: AnalysisResult,
    domain_names: set[str],
) -> dict[str, str]:
    """Find sub-domain packages/namespaces within the domain layer.

    Skips structural names (model, port, service…) that represent
    DDD building blocks rather than business sub-domains.
    """
    sub_domains: dict[str, str] = {}
    for node in l1.nodes:
        if node.label not in ("PythonPackage", "PHPNamespace", "TSPackage"):
            continue
        name = node.properties.get("name", "")
        parts = name.split(".")
        for i, part in enumerate(parts):
            if part.lower() in domain_names and i + 1 < len(parts):
                sub = parts[i + 1].lower()
                if sub not in _STRUCTURAL_NAMES:
                    sub_domains[sub] = node.fqn
    return sub_domains


# ---------------------------------------------------------------------------
# Aggregate detection
# ---------------------------------------------------------------------------


def _build_reference_graph(
    entity_fqns: set[str],
    l3: AnalysisResult | None,
) -> tuple[dict[str, set[str]], dict[str, int]]:
    """Build entity-to-entity referrer sets and total reference counts.

    Returns (entity_referrers, total_ref_count) from USES_TYPE edges.
    """
    entity_referrers: dict[str, set[str]] = {fqn: set() for fqn in entity_fqns}
    total_ref_count: dict[str, int] = {fqn: 0 for fqn in entity_fqns}
    if l3:
        for edge in l3.edges:
            if edge.edge_type == "USES_TYPE" and edge.target_fqn in entity_fqns:
                total_ref_count[edge.target_fqn] += 1
                if edge.source_fqn in entity_fqns:
                    entity_referrers[edge.target_fqn].add(edge.source_fqn)
    return entity_referrers, total_ref_count


def _compute_absorbed_entities(
    entity_fqns: set[str],
    entity_referrers: dict[str, set[str]],
    total_ref_count: dict[str, int],
) -> dict[str, str]:
    """Determine which entities are absorbed into another's aggregate.

    An entity is absorbed only if exclusively referenced by exactly
    one other entity and no non-entity classes reference it.

    Returns mapping of absorbed FQN → root FQN.
    """
    absorbed: dict[str, str] = {}
    for fqn in entity_fqns:
        referrers = entity_referrers[fqn]
        if len(referrers) == 1 and total_ref_count[fqn] == 1:
            root = next(iter(referrers))
            if root not in absorbed:
                absorbed[fqn] = root
    return absorbed


def _collect_aggregate_roots(
    entities: list[NodeData],
    absorbed: dict[str, str],
    project_id: str,
) -> list[dict]:
    """Build aggregate dicts from non-absorbed (root) entities.

    An aggregate is named by its root: `aggregate/<name>`, and `aggregate/<name>@<hash of the root's
    fqn>` for each root whose name another root shares — Keycloak's JPA and Infinispan `RealmAdapter`
    were one node (2026-10-06). The plain name is kept where it is unique, because every domain class of
    the project is read here on every run (`ai_council_plugins.node_identity`).
    """
    roots = [entity for entity in entities if entity.fqn not in absorbed]
    named = distinct_names([
        (str(root.properties.get("name", "Unknown")), without_project(root.fqn)) for root in roots
    ])
    return [
        {
            "name": root.properties.get("name", "Unknown"),
            "fqn": f"{project_id}::aggregate/{name}",
            "root_entity": root,
            "entities": [e for e in entities if absorbed.get(e.fqn) == root.fqn],
        }
        for root, name in zip(roots, named, strict=True)
    ]


def detect_aggregates(
    entities: list[NodeData],
    value_objects: list[NodeData],
    context: AnalysisContext,
) -> list[dict]:
    """Detect aggregates by grouping entities.

    Algorithm:
      1. Each entity starts as its own aggregate root.
      2. If entity B is exclusively referenced by entity A (via USES_TYPE),
         B is absorbed into A's aggregate.
      3. Non-absorbed entities become aggregate roots.
    """
    if not entities:
        return []

    l3 = context.previous_results.get("L3_metrics")
    entity_fqns = {e.fqn for e in entities}
    referrers, ref_counts = _build_reference_graph(entity_fqns, l3)
    absorbed = _compute_absorbed_entities(entity_fqns, referrers, ref_counts)
    return _collect_aggregate_roots(entities, absorbed, context.project_id)


# ---------------------------------------------------------------------------
# Context map detection
# ---------------------------------------------------------------------------


def _detect_relationship(
    ctx_a: dict,
    ctx_b: dict,
    depends_on: list[EdgeData],
) -> dict | None:
    """Detect a context map relationship between two bounded contexts.

    Returns a relationship dict or None if no dependency exists.
    """
    a_fqns = ctx_a["structural_fqns"]
    b_fqns = ctx_b["structural_fqns"]

    a_to_b = any(
        _fqn_matches_any(e.source_fqn, a_fqns)
        and _fqn_matches_any(e.target_fqn, b_fqns)
        for e in depends_on
    )
    b_to_a = any(
        _fqn_matches_any(e.source_fqn, b_fqns)
        and _fqn_matches_any(e.target_fqn, a_fqns)
        for e in depends_on
    )

    if a_to_b and b_to_a:
        return {"source": ctx_a, "target": ctx_b, "type": "shared_kernel"}
    if a_to_b:
        return {"source": ctx_a, "target": ctx_b, "type": "customer_supplier"}
    if b_to_a:
        return {"source": ctx_b, "target": ctx_a, "type": "customer_supplier"}
    return None


def detect_context_maps(
    bounded_contexts: list[dict],
    context: AnalysisContext,
) -> list[dict]:
    """Detect context map relationships between bounded contexts.

    Relationship types (from Eric Evans / Context Mapper):
      - shared_kernel: bidirectional dependencies
      - customer_supplier: unidirectional dependency
    """
    if len(bounded_contexts) < 2:
        return []

    l2 = context.previous_results.get("L2_dependencies")
    if not l2:
        return []

    depends_on = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
    maps: list[dict] = []
    for i, ctx_a in enumerate(bounded_contexts):
        for ctx_b in bounded_contexts[i + 1 :]:
            rel = _detect_relationship(ctx_a, ctx_b, depends_on)
            if rel:
                maps.append(rel)
    return maps


def _fqn_matches_any(fqn: str, prefixes: list[str]) -> bool:
    """Check if FQN starts with any of the given prefixes."""
    return any(fqn.startswith(p) for p in prefixes)


# ---------------------------------------------------------------------------
# Output builder
# ---------------------------------------------------------------------------


def _build_bounded_context_output(
    bounded_contexts: list[dict],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build BoundedContext nodes and CONTAINS edges."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for bc in bounded_contexts:
        nodes.append(NodeData(
            fqn=bc["fqn"],
            label="BoundedContext",
            properties={
                "name": bc["name"],
                "detected_by": bc["detected_by"],
            },
        ))
        for struct_fqn in bc["structural_fqns"]:
            edges.append(EdgeData(
                source_fqn=bc["fqn"],
                target_fqn=struct_fqn,
                edge_type="CONTAINS",
            ))
    return nodes, edges


def _aggregate_edges(
    agg: dict,
    bc_fqn: str | None,
) -> list[EdgeData]:
    """Build edges for a single aggregate (BELONGS_TO, HAS_ROOT, HAS_ENTITY)."""
    edges: list[EdgeData] = []
    if bc_fqn:
        edges.append(EdgeData(
            source_fqn=agg["fqn"], target_fqn=bc_fqn, edge_type="BELONGS_TO",
        ))
    edges.append(EdgeData(
        source_fqn=agg["fqn"], target_fqn=agg["root_entity"].fqn, edge_type="HAS_ROOT",
    ))
    for entity in agg["entities"]:
        edges.append(EdgeData(
            source_fqn=agg["fqn"], target_fqn=entity.fqn, edge_type="HAS_ENTITY",
        ))
    return edges


def _build_aggregate_output(
    aggregates: list[dict],
    bounded_contexts: list[dict],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build Aggregate nodes with HAS_ROOT, HAS_ENTITY, BELONGS_TO edges."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    bc_fqn = bounded_contexts[0]["fqn"] if bounded_contexts else None
    for agg in aggregates:
        nodes.append(NodeData(
            fqn=agg["fqn"],
            label="Aggregate",
            properties={
                "name": agg["name"],
                "root_entity_fqn": agg["root_entity"].fqn,
                "entity_count": len(agg["entities"]) + 1,
            },
        ))
        edges.extend(_aggregate_edges(agg, bc_fqn))
    return nodes, edges


def _build_domain_event_output(
    domain_events: list[NodeData],
    project_id: str,
    l3: AnalysisResult,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build DomainEvent nodes and PUBLISHED_BY edges.

    An event is named by its class, with the hash of the class's fqn when another event class shares the
    name (as an aggregate is named, `_collect_aggregate_roots`).
    """
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    named = distinct_names([
        (str(event_cls.properties.get("name", "Unknown")), without_project(event_cls.fqn))
        for event_cls in domain_events
    ])
    for event_cls, unique_name in zip(domain_events, named, strict=True):
        event_name = event_cls.properties.get("name", "Unknown")
        event_fqn = f"{project_id}::domain_event/{unique_name}"
        nodes.append(NodeData(
            fqn=event_fqn,
            label="DomainEvent",
            properties={
                "name": event_name,
                "class_fqn": event_cls.fqn,
            },
        ))
        for edge in l3.edges:
            if edge.edge_type == "USES_TYPE" and edge.target_fqn == event_cls.fqn:
                edges.append(EdgeData(
                    source_fqn=event_fqn,
                    target_fqn=edge.source_fqn,
                    edge_type="PUBLISHED_BY",
                ))
    return nodes, edges


def _build_context_map_edges(context_maps: list[dict]) -> list[EdgeData]:
    """Build CONTEXT_MAP edges between bounded contexts."""
    return [
        EdgeData(
            source_fqn=cmap["source"]["fqn"],
            target_fqn=cmap["target"]["fqn"],
            edge_type="CONTEXT_MAP",
            properties={"type": cmap["type"]},
        )
        for cmap in context_maps
    ]


def _build_output(
    context: AnalysisContext,
    bounded_contexts: list[dict],
    aggregates: list[dict],
    domain_events: list[NodeData],
    l3: AnalysisResult,
    context_maps: list[dict],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build output nodes and edges."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []

    bc_nodes, bc_edges = _build_bounded_context_output(bounded_contexts)
    agg_nodes, agg_edges = _build_aggregate_output(aggregates, bounded_contexts)
    evt_nodes, evt_edges = _build_domain_event_output(
        domain_events, context.project_id, l3,
    )
    cm_edges = _build_context_map_edges(context_maps)

    nodes.extend(bc_nodes)
    nodes.extend(agg_nodes)
    nodes.extend(evt_nodes)
    edges.extend(bc_edges)
    edges.extend(agg_edges)
    edges.extend(evt_edges)
    edges.extend(cm_edges)

    return nodes, edges


# ---------------------------------------------------------------------------
# Plugin
# ---------------------------------------------------------------------------


def _empty_metadata() -> dict:
    """Return empty metadata for when required layers are missing."""
    return {
        "bounded_context_count": 0,
        "aggregate_count": 0,
        "domain_event_count": 0,
        "entity_count": 0,
        "value_object_count": 0,
        "domain_service_count": 0,
        "port_count": 0,
        "context_map_count": 0,
        "bounded_contexts": [],
        "aggregates": [],
        "classification": {
            "entities": [],
            "value_objects": [],
            "domain_events": [],
            "domain_services": [],
            "ports": [],
        },
    }


def _classify_domain_classes(
    domain_classes: list[NodeData],
    l3: AnalysisResult,
) -> dict[str, list[NodeData]]:
    """Classify domain classes into DDD tactical types.

    Returns a dict with keys: entity, value_object, domain_event,
    domain_service, port — each mapping to a list of NodeData.
    """
    buckets: dict[str, list[NodeData]] = {
        "entity": [],
        "value_object": [],
        "domain_event": [],
        "domain_service": [],
        "port": [],
    }
    for cls in domain_classes:
        kind = classify_domain_class(cls, l3)
        buckets[kind].append(cls)
    return buckets


def _build_metadata(
    bounded_contexts: list[dict],
    aggregates: list[dict],
    buckets: dict[str, list[NodeData]],
    context_maps: list[dict],
) -> dict:
    """Build metadata dict from analysis results."""
    return {
        "bounded_context_count": len(bounded_contexts),
        "aggregate_count": len(aggregates),
        "domain_event_count": len(buckets["domain_event"]),
        "entity_count": len(buckets["entity"]),
        "value_object_count": len(buckets["value_object"]),
        "domain_service_count": len(buckets["domain_service"]),
        "port_count": len(buckets["port"]),
        "context_map_count": len(context_maps),
        "bounded_contexts": [bc["name"] for bc in bounded_contexts],
        "aggregates": [a["name"] for a in aggregates],
        "classification": {
            key: sorted(n.properties.get("name", "?") for n in items)
            for key, items in {
                "entities": buckets["entity"],
                "value_objects": buckets["value_object"],
                "domain_events": buckets["domain_event"],
                "domain_services": buckets["domain_service"],
                "ports": buckets["port"],
            }.items()
        },
    }


def _get_domain_classes(l3: AnalysisResult, domain_names: set[str]) -> list[NodeData]:
    """Filter L3 class nodes that belong to a domain layer."""
    return [
        cls for cls in l3.nodes
        if cls.label == "Class" and is_in_domain_layer(cls.fqn, domain_names)
    ]


def _run_analysis(
    context: AnalysisContext,
    l3: AnalysisResult,
    l4: AnalysisResult,
) -> AnalysisResult:
    """Execute the full DDD detection pipeline."""
    domain_names = _get_domain_group_names(l4)
    buckets = _classify_domain_classes(_get_domain_classes(l3, domain_names), l3)
    bounded_contexts = detect_bounded_contexts(context, domain_names)
    aggregates = detect_aggregates(buckets["entity"], buckets["value_object"], context)
    context_maps = detect_context_maps(bounded_contexts, context)

    nodes, edges = _build_output(
        context, bounded_contexts, aggregates,
        buckets["domain_event"], l3, context_maps,
    )
    return AnalysisResult(
        layer="L7_ddd",
        language=context.language,
        nodes=nodes,
        edges=edges,
        metadata=_build_metadata(bounded_contexts, aggregates, buckets, context_maps),
    )


class DDDAnalysisPlugin:
    """L7: DDD Analysis — bounded contexts, aggregates, domain events.

    Language-agnostic — reads L1, L2, L3, L4 results.

    Creates:
      - BoundedContext nodes + CONTAINS edges
      - Aggregate nodes + BELONGS_TO, HAS_ROOT, HAS_ENTITY edges
      - DomainEvent nodes + PUBLISHED_BY edges
      - CONTEXT_MAP edges between bounded contexts
    """

    @hookimpl
    def analyze_ddd(self, context: AnalysisContext) -> AnalysisResult:
        l3 = context.previous_results.get("L3_metrics")
        l4 = context.previous_results.get("L4_architecture")
        if not l3 or not l4:
            return AnalysisResult(
                layer="L7_ddd",
                language=context.language,
                metadata=_empty_metadata(),
            )
        return _run_analysis(context, l3, l4)
