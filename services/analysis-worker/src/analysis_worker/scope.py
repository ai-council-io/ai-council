"""Affected scope computation and content hashing for incremental analysis.

Given a list of changed file paths, queries Neo4j to determine which
entities (modules, packages, classes, functions) are affected and whether
a structural change occurred (packages added/removed).

Content hashing compares a layer's current input data with the hash stored
from the previous run, enabling skip-if-unchanged logic for L4, L7, L8.
"""

from __future__ import annotations

import hashlib
import json
import logging

from ai_council_plugins.context import AffectedScope
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest
from ai_council_shared.file_discovery import LANGUAGE_EXTENSIONS
from ai_council_shared.graph_labels import (
    CODE_MODULE_MARKER,
    CODE_PACKAGE_MARKER,
    governed_exclusion,
    project_scope_match,
)
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from analysis_worker.config import settings

logger = logging.getLogger(__name__)


async def compute_affected_scope(
    project_id: str,
    changed_files: list[str],
    scopes: list[str] | None = None,
) -> AffectedScope:
    """Compute the affected scope from a list of changed file paths.

    Queries Neo4j to resolve:
    - Module FQNs for changed files
    - Package FQNs containing those modules
    - Class/Function FQNs defined in changed files
    - Direct importers of changed modules (cascade targets)
    - Whether a structural change occurred (packages added/removed)

    ``scopes`` is the ordered layer set a branch reader sees (ADR-061 §5,
    ``visibility.read_layers``). Defaulting to the base project alone keeps the
    behaviour every existing caller has. It matters for an overlay recompute:
    an importer of a changed module may exist ONLY in the branch, and asking the
    base graph alone would leave it out of the affected set — so the file that
    actually breaks is the one not re-analysed.
    """
    scopes = scopes or [project_id]
    changed_set = frozenset(changed_files)

    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        # 1. Module FQNs for changed file paths
        changed_module_fqns = await _query_module_fqns(stub, project_id, scopes, changed_files)

        # 2. Package FQNs containing changed modules
        changed_package_fqns = await _query_package_fqns(stub, project_id, scopes, changed_module_fqns)

        # 3. Class/Function FQNs in changed files
        entity_fqns = await _query_entity_fqns(stub, project_id, scopes, changed_files)
        changed_class_fqns = entity_fqns["classes"]
        changed_function_fqns = entity_fqns["functions"]

        # 4. Direct importers — files that IMPORT changed modules
        importer_file_paths = await _query_importer_file_paths(
            stub, project_id, scopes, changed_module_fqns,
        )

        # 5. Class/Function FQNs in importer files (cascade targets)
        if importer_file_paths:
            importer_entities = await _query_entity_fqns(
                stub, project_id, scopes, list(importer_file_paths),
            )
            cascade_class_fqns = importer_entities["classes"]
            cascade_function_fqns = importer_entities["functions"]
        else:
            cascade_class_fqns = set()
            cascade_function_fqns = set()

        # 6. Detect structural change — compare current packages with stored L1 metadata
        structural_change = await _detect_structural_change(
            stub, project_id, scopes, changed_package_fqns,
        )

        affected_classes = changed_class_fqns | cascade_class_fqns
        affected_functions = changed_function_fqns | cascade_function_fqns

        scope = AffectedScope(
            changed_file_paths=changed_set,
            changed_module_fqns=frozenset(changed_module_fqns),
            changed_package_fqns=frozenset(changed_package_fqns),
            affected_class_fqns=frozenset(affected_classes),
            affected_function_fqns=frozenset(affected_functions),
            structural_change=structural_change,
        )

        logger.info(
            "Affected scope: files=%d, modules=%d, packages=%d, "
            "classes=%d, functions=%d, structural_change=%s",
            len(scope.changed_file_paths),
            len(scope.changed_module_fqns),
            len(scope.changed_package_fqns),
            len(scope.affected_class_fqns),
            len(scope.affected_function_fqns),
            scope.structural_change,
        )
        return scope

    finally:
        await close_channel_safely(channel)


# ---------------------------------------------------------------------------
# Neo4j queries
# ---------------------------------------------------------------------------


#: The reads below narrow a code label by project. Each starts from `Entity(project_id)` and keeps the
#: label as a test: a label has no index on `project_id`, so `(n:CodeModule)` narrowed by project read
#: every module of every project — 14.6 s on the stand (knowledge/note/83f3560a763344c9a3338c5735aff572).
#: Sent through `Query`, each declares `governed_exclusion`: the plan guard refuses an `:Entity` anchor
#: without it (ADR-078).
_MODULE_FQNS_CYPHER = (
    f"{project_scope_match('n', CODE_MODULE_MARKER, project='$pids', operator='IN')}"
    f"AND n.path IN $paths AND {governed_exclusion('n')} "
    "RETURN n.fqn AS fqn"
)
_PACKAGE_COUNT_CYPHER = (
    f"{project_scope_match('n', CODE_PACKAGE_MARKER, project='$pids', operator='IN')}"
    f"AND {governed_exclusion('n')} "
    "RETURN count(n) AS cnt"
)
_PROJECT_PACKAGE_FQNS_CYPHER = (
    f"{project_scope_match('n', CODE_PACKAGE_MARKER)}AND {governed_exclusion('n')} "
    "RETURN n.fqn AS fqn ORDER BY fqn"
)
_PACKAGE_DEPENDENCIES_CYPHER = (
    f"{project_scope_match('s', CODE_PACKAGE_MARKER)}AND {governed_exclusion('s')} "
    "MATCH (s)-[r:DEPENDS_ON]->(t) "
    "RETURN s.fqn AS src, t.fqn AS tgt ORDER BY src, tgt"
)
_PACKAGE_COUPLING_CYPHER = (
    f"{project_scope_match('s', CODE_PACKAGE_MARKER)}AND {governed_exclusion('s')} "
    "MATCH (s)-[r:DEPENDS_ON]->(t) "
    "RETURN s.fqn AS src, t.fqn AS tgt, "
    "s.afferent_coupling AS ca, s.efferent_coupling AS ce, s.instability AS inst "
    "ORDER BY src, tgt"
)
_CLASS_FQNS_CYPHER = (
    f"{project_scope_match('c', 'Class')}AND {governed_exclusion('c')} "
    "RETURN c.fqn AS fqn ORDER BY fqn"
)
_CLASS_USES_TYPE_CYPHER = (
    f"{project_scope_match('s', 'Class')}AND {governed_exclusion('s')} "
    "MATCH (s)-[r:USES_TYPE]->(t) "
    "RETURN s.fqn AS src, t.fqn AS tgt ORDER BY src, tgt"
)


async def _query_module_fqns(
    stub: GraphServiceStub,
    project_id: str,
    scopes: list[str],
    file_paths: list[str],
) -> set[str]:
    """Find module FQNs for the given file paths."""
    if not file_paths:
        return set()
    resp = await stub.query(QueryRequest(
        cypher=_MODULE_FQNS_CYPHER,
        parameters={"pids": json.dumps(scopes), "paths": json.dumps(file_paths)},
        project_id=project_id,
    ))
    return {row["fqn"] for row in query_rows(resp) if row.get("fqn")}


#: Both lookups find modules by fqn, and `:Entity` on that end is what lets the planner seek them.
#: Unlabelled, they read every `CodePackage` or every `IMPORTS` relationship in the store and
#: filtered (tests/integration/test_no_lookup_by_fqn_scans_the_graph_neo4j.py). Every node carries
#: `:Entity`, so the label narrows nothing — and a lookup through `:Entity` must say which governed
#: labels it will not reach, or the Query RPC refuses it (AF-240).
_PACKAGE_FQNS_CYPHER = (
    "MATCH (pkg)-[:CONTAINS]->(m:Entity) "
    f"WHERE m.fqn IN $fqns AND m.project_id IN $pids AND pkg:CodePackage AND {governed_exclusion('m')} "
    "RETURN DISTINCT pkg.fqn AS fqn"
)
_IMPORTER_FILE_PATHS_CYPHER = (
    "MATCH (src)-[:IMPORTS]->(tgt:Entity) "
    f"WHERE tgt.fqn IN $fqns AND tgt.project_id IN $pids AND src.project_id IN $pids "
    f"AND {governed_exclusion('tgt')} "
    "RETURN DISTINCT src.path AS path"
)


async def _query_package_fqns(
    stub: GraphServiceStub,
    project_id: str,
    scopes: list[str],
    module_fqns: set[str],
) -> set[str]:
    """Find parent package FQNs for the given modules."""
    if not module_fqns:
        return set()
    resp = await stub.query(QueryRequest(
        cypher=_PACKAGE_FQNS_CYPHER,
        parameters={"pids": json.dumps(scopes), "fqns": json.dumps(list(module_fqns))},
        project_id=project_id,
    ))
    return {row["fqn"] for row in query_rows(resp) if row.get("fqn")}


# `:Entity` is the index key (`Entity(project_id)`); unlabelled, the pattern planned as a union scan of
# every Class and Function in the store.
_CODE_ENTITIES_IN_FILES_CYPHER = (
    "MATCH (n:Entity) "
    "WHERE n.project_id IN $pids "
    "  AND n.file_path IN $paths "
    "  AND (n:Class OR n:Function) "
    f"  AND {governed_exclusion('n')} "
    "RETURN n.fqn AS fqn, labels(n) AS labels"
)


async def _query_entity_fqns(
    stub: GraphServiceStub,
    project_id: str,
    scopes: list[str],
    file_paths: list[str],
) -> dict[str, set[str]]:
    """Find Class and Function FQNs defined in the given file paths."""
    if not file_paths:
        return {"classes": set(), "functions": set()}
    resp = await stub.query(QueryRequest(
        cypher=_CODE_ENTITIES_IN_FILES_CYPHER,
        parameters={"pids": json.dumps(scopes), "paths": json.dumps(file_paths)},
        project_id=project_id,
    ))
    classes: set[str] = set()
    functions: set[str] = set()
    for row in query_rows(resp):
        fqn = row.get("fqn") or ""
        labels = row.get("labels") or []
        if "Class" in labels:
            classes.add(fqn)
        if "Function" in labels:
            functions.add(fqn)
    return {"classes": classes, "functions": functions}


async def _query_importer_file_paths(
    stub: GraphServiceStub,
    project_id: str,
    scopes: list[str],
    module_fqns: set[str],
) -> set[str]:
    """Find file paths of modules that directly import the given modules."""
    if not module_fqns:
        return set()
    resp = await stub.query(QueryRequest(
        cypher=_IMPORTER_FILE_PATHS_CYPHER,
        parameters={"pids": json.dumps(scopes), "fqns": json.dumps(list(module_fqns))},
        project_id=project_id,
    ))
    return {row["path"] for row in query_rows(resp) if row.get("path")}


async def _detect_structural_change(
    stub: GraphServiceStub,
    project_id: str,
    scopes: list[str],
    changed_package_fqns: set[str],
) -> bool:
    """Detect if a structural change occurred.

    Compares the stored L1 package count with the current graph to determine
    if packages were added or removed.  Also returns True if any of the
    changed files belong to a package that didn't exist during last analysis.
    """
    if not changed_package_fqns:
        return False

    # Check if the stored L1 metadata has a package count we can compare.
    # A mismatch indicates packages were added or removed.
    resp = await stub.query(QueryRequest(
        cypher="""
            MATCH (n:LayerMetadata {project_id: $pid, layer: 'L1_structure'})
            RETURN n.metadata_json AS meta
        """,
        # The base project's own L1: metadata is written per project, not per overlay.
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    rows = query_rows(resp)
    if not rows:
        # No L1 metadata — treat as structural change (first analysis)
        return True

    meta = json.loads(rows[0].get("meta") or "{}")

    # Extract stored package FQNs from L1 metadata
    stored_packages: set[str] = set()
    for key in ("package_fqns", "namespace_fqns"):
        pkg_data = meta.get(key, {})
        if isinstance(pkg_data, dict):
            stored_packages.update(pkg_data.values())

    # Multi-language: metadata may be namespaced by language
    for lang_key in LANGUAGE_EXTENSIONS:
        lang_meta = meta.get(lang_key)
        if isinstance(lang_meta, dict):
            for key in ("package_fqns", "namespace_fqns"):
                pkg_data = lang_meta.get(key, {})
                if isinstance(pkg_data, dict):
                    stored_packages.update(pkg_data.values())

    # If any changed package wasn't in the stored set, it's new → structural change
    if changed_package_fqns - stored_packages:
        return True

    # Also check current count vs stored count
    resp2 = await stub.query(QueryRequest(
        cypher=_PACKAGE_COUNT_CYPHER,
        parameters={"pids": json.dumps(scopes)},
        project_id=project_id,
    ))
    current_count = next((int(row.get("cnt") or 0) for row in query_rows(resp2)), 0)

    stored_count = len(stored_packages)
    return current_count != stored_count


# ---------------------------------------------------------------------------
# Content hashing for layer skip logic
# ---------------------------------------------------------------------------


async def compute_layer_input_hash(
    project_id: str,
    layer_key: str,
) -> str:
    """Compute a content hash for a layer's input data.

    Used to determine if a layer can be skipped during incremental analysis.
    The hash covers the layer's primary input data from Neo4j.
    """
    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        if layer_key == "L4_architecture":
            return await _hash_l4_input(stub, project_id)
        if layer_key == "L7_ddd":
            return await _hash_l7_input(stub, project_id)
        if layer_key == "L8_smells_arch":
            return await _hash_l8_arch_input(stub, project_id)

        return ""
    finally:
        await close_channel_safely(channel)


async def get_layer_content_hash(
    project_id: str,
    layer_key: str,
) -> str | None:
    """Read the stored content hash from a layer's LayerMetadata node."""
    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        resp = await stub.query(QueryRequest(
            cypher="""
                MATCH (n:LayerMetadata {project_id: $pid, layer: $layer})
                RETURN n.content_hash AS hash
            """,
            parameters={"pid": project_id, "layer": layer_key},
            project_id=project_id,
        ))
        return next((row.get("hash") or None for row in query_rows(resp)), None)
    finally:
        await close_channel_safely(channel)


async def _hash_l4_input(stub: GraphServiceStub, project_id: str) -> str:
    """Hash L4 input: component FQNs + DEPENDS_ON edges between packages."""
    resp = await stub.query(QueryRequest(
        cypher=_PROJECT_PACKAGE_FQNS_CYPHER,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    component_fqns = [row.get("fqn") or "" for row in query_rows(resp)]

    resp2 = await stub.query(QueryRequest(
        cypher=_PACKAGE_DEPENDENCIES_CYPHER,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    dep_edges = [(row.get("src") or "", row.get("tgt") or "") for row in query_rows(resp2)]

    data = json.dumps({"components": component_fqns, "deps": dep_edges}, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


async def _hash_l7_input(stub: GraphServiceStub, project_id: str) -> str:
    """Hash L7 input: domain classes + USES_TYPE edges + ArchGroup names."""
    resp = await stub.query(QueryRequest(
        cypher=_CLASS_FQNS_CYPHER,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    class_fqns = [row.get("fqn") or "" for row in query_rows(resp)]

    resp2 = await stub.query(QueryRequest(
        cypher=_CLASS_USES_TYPE_CYPHER,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    uses_edges = [(row.get("src") or "", row.get("tgt") or "") for row in query_rows(resp2)]

    resp3 = await stub.query(QueryRequest(
        cypher="""
            MATCH (g:ArchGroup {project_id: $pid})
            RETURN g.name AS name
            ORDER BY name
        """,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    arch_groups = [row.get("name") or "" for row in query_rows(resp3)]

    data = json.dumps(
        {"classes": class_fqns, "uses_type": uses_edges, "arch_groups": arch_groups},
        sort_keys=True,
    )
    return hashlib.sha256(data.encode()).hexdigest()


async def _hash_l8_arch_input(stub: GraphServiceStub, project_id: str) -> str:
    """Hash L8 arch-smell input: DEPENDS_ON edges + coupling metrics."""
    resp = await stub.query(QueryRequest(
        cypher=_PACKAGE_COUPLING_CYPHER,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    entries = [
        {
            "src": row.get("src") or "",
            "tgt": row.get("tgt") or "",
            "ca": row.get("ca", "0"),
            "ce": row.get("ce", "0"),
            "inst": row.get("inst", "0"),
        }
        for row in query_rows(resp)
    ]

    data = json.dumps(entries, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()
