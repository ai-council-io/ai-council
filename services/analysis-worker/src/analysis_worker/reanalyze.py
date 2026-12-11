"""Per-file incremental re-analysis (L1 + L2 + L3 + L6 + cascade).

Triggered by Claude Code hooks after Write/Edit/MultiEdit.  Processes a single
file through L1-L3+L6 analysis plugins, updates Neo4j and Qdrant, detects
stale references, and cascades to direct importers (1 level deep).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_council_plugins.context import (
    AffectedScope,
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l1_structure.filesystem import scan_file
from ai_council_plugins.runner import create_plugin_manager
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    QueryRequest,
    RebindEntitiesRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    StateServiceStub,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsRequest,
    UpsertRequest,
    VectorPoint,
    VectorServiceStub,
)
from ai_council_shared.embedding_text import cap_embedding_text, embedding_text_hash
from ai_council_shared.file_discovery import (
    AMBIGUOUS_EXTENSIONS,
    LANGUAGE_EXTENSIONS,
    is_ignored,
    resolve_ambiguous_language,
)
from ai_council_shared.graph_batch import upsert_rows
from ai_council_shared.graph_labels import (
    CODE_MODULE_MARKER,
    MODULE_LABELS,
    governed_exclusion,
    project_scope_match,
)
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.vector_point_ids import analysis_point_id

from analysis_worker.config import settings
from analysis_worker.repo_paths import (
    normalize_incremental_path,
    repo_dir_names,
)
from analysis_worker.storage import (
    LABEL_TO_COLLECTION,
    VECTOR_BATCH_SIZE,
    VECTORIZABLE_LABELS,
    edge_row,
    fold_rows,
    node_row,
    node_to_text,
    send_in_batches,
    stringify_properties,
)

logger = logging.getLogger(__name__)

# Extension → Language enum mapping (built from LANGUAGE_EXTENSIONS).
_EXT_TO_LANGUAGE: dict[str, Language] = {}
for _lang_name, _exts in LANGUAGE_EXTENSIONS.items():
    try:
        _lang_enum = Language(_lang_name)
    except ValueError:
        continue
    for _ext in _exts:
        _EXT_TO_LANGUAGE[_ext] = _lang_enum

# Source extensions that trigger re-analysis (incl. ambiguous ones like .h,
# which are resolved to a concrete language in _detect_language).
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    _EXT_TO_LANGUAGE.keys() | AMBIGUOUS_EXTENSIONS.keys()
)


@dataclass
class ReanalyzeResult:
    """Result of per-file re-analysis."""

    nodes_stored: int = 0
    edges_stored: int = 0
    vectors_stored: int = 0
    cascade_files: int = 0
    stale_fqns: int = 0
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def reanalyze_file(project_id: str, relative_path: str) -> ReanalyzeResult:
    """Re-analyze a single file: inventory + (L1 + L2 + L3 + L6 + cascade).

    EVERY file in the project is a graph entity, whether or not we have a
    parser for it. The filesystem inventory (a ``:File`` node plus its
    ancestor ``:Directory`` chain — the same nodes a full L0_filesystem scan
    produces) runs for any extension; the language plugins run on top of it
    only when the file has a grammar. Bailing out early on an unknown
    extension, as this function used to, left every shell script, Markdown
    doc and YAML config created between two full analyses invisible to the
    graph — and therefore unreachable for the conventions and knowledge
    bound to it.

    Args:
        project_id: UUID of the project.
        relative_path: Path relative to project root (e.g. ``services/api/main.py``).

    Returns:
        Statistics about what was stored/updated.
    """
    result = ReanalyzeResult()

    # 1. Resolve project path from state-service.
    project_path = await _get_project_path(project_id)
    if not project_path:
        result.errors.append(f"Project {project_id} not found in state-service")
        return result

    # ADR-046 (M2.6): hook-sent paths are repo-blind; map them onto the
    # multi-repo root by existence (no-op for legacy single-repo roots).
    relative_path = normalize_incremental_path(project_path, relative_path)

    file_path = project_path / relative_path

    # The incremental graph must contain exactly what a full scan would:
    # anything the walk excludes (.gitignore, ALWAYS_SKIP, symlinked files) is
    # not part of the project, whatever a hook happens to send us.
    #
    # The gate applies only to a file that EXISTS. A deleted one must always
    # reach the cleanup below: it may have been indexed before it was ignored,
    # and its repo-blind path cannot be disk-normalized (nothing is left to
    # probe), so testing it against the container root's .gitignore would be
    # asking the wrong question anyway.
    if file_path.exists() and is_ignored(project_path, relative_path):
        logger.info("Ignored path (gitignore/skip-list), skipping: %s", relative_path)
        return result

    language = _detect_language(file_path)

    logger.info(
        "Reanalyzing file: project=%s, path=%s, language=%s",
        project_id, relative_path, language.value if language else "none",
    )

    graph_stub, graph_channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:

        # 2. Query existing entity FQNs (for stale detection).
        old_fqns = await _get_file_entity_fqns(graph_stub, project_id, relative_path)

        # 2b. ADR-046: a DELETED file cannot be disk-normalized (nothing
        # exists to probe), so a repo-blind path may miss the graph's
        # prefixed node. Probe the graph for prefixed variants and adopt
        # the first that has entities — the cleanup below then targets the
        # right node instead of silently leaving it stale.
        if not file_path.exists() and not old_fqns:
            for repo_name in repo_dir_names(project_path):
                prefixed = f"{repo_name}/{relative_path}"
                prefixed_fqns = await _get_file_entity_fqns(
                    graph_stub, project_id, prefixed,
                )
                if prefixed_fqns:
                    relative_path = prefixed
                    file_path = project_path / relative_path
                    old_fqns = prefixed_fqns
                    break

        # 3. Handle deleted files. Reached for ANY extension — the file is
        # gone, so its node must go too, parser or not.
        if not file_path.exists():
            await _delete_vectors_for_old_fqns(old_fqns)
            await _cleanup_file_nodes(
                graph_stub, project_id, relative_path, drop_file_node=True,
            )
            result.stale_fqns = len(old_fqns)
            if old_fqns:
                logger.info(
                    "File deleted, cleaned up %d FQNs: %s", len(old_fqns), relative_path,
                )
            else:
                # Neither on disk nor in the graph: this pass did NOTHING, and "cleaned up 0"
                # read as a normal deletion. That sentence was the whole visible trace of a
                # project whose every edit resolved to nothing (a `local` tree with no `.git`
                # — `repo_paths.repo_dir_names`), so it names the root it looked under now.
                logger.warning(
                    "Reanalysis found no file at %s and no node for %r either — nothing was "
                    "done; if the file does exist, the path did not resolve onto this "
                    "project's root layout",
                    file_path, relative_path,
                )
            return result

        # 4. Delete vectors for old FQNs BEFORE cleaning up Neo4j nodes.
        await _delete_vectors_for_old_fqns(old_fqns)

        # 5. Clean up the entities this run re-emits. The :File node itself
        # is refreshed in place, never deleted — see _cleanup_file_nodes.
        await _cleanup_file_nodes(
            graph_stub, project_id, relative_path, drop_file_node=False,
        )

        # 6. Filesystem inventory — runs for every file, parsed or not.
        inventory = scan_file(project_id, project_path, relative_path)
        nodes: list[NodeData] = list(inventory.nodes)
        edges: list[EdgeData] = list(inventory.edges)

        # 7. Language plugins on top, when the file has a grammar.
        full_l1_meta: dict[str, Any] = {}
        if language:
            full_l1_meta = await _load_l1_metadata(graph_stub, project_id, language)
            plugin_nodes, plugin_edges = await _run_plugins_for_file(
                project_id, project_path, file_path, language, full_l1_meta,
            )
            nodes.extend(plugin_nodes)
            edges.extend(plugin_edges)

        # 8. Store results in Neo4j + Qdrant.
        n_stored, e_stored = await _store_graph_results(
            graph_stub, project_id, nodes, edges,
        )
        result.nodes_stored = n_stored
        result.edges_stored = e_stored
        result.vectors_stored = await _store_vector_results(project_id, nodes)

        # 9. Count the entities that disappeared from this file. There is
        # nothing left to do about their edges: the nodes were DETACH DELETEd
        # in step 5, which took their edges with them. (An earlier
        # ``_mark_stale_edges`` pass ran here and set ``r.stale = true`` on
        # them — after they no longer existed, and on a property no reader in
        # the system ever looked at. It was removed rather than repaired.)
        new_fqns = {n.fqn for n in nodes}
        result.stale_fqns = len(old_fqns - new_fqns)

        # 10. Re-bind conventions and knowledge to what we just wrote. The
        # nodes of an edited file are re-created (losing their inbound
        # APPLIES_TO/DOCUMENTS edges), and a file created since the last
        # full analysis never had any — without this the file exists in the
        # graph but no rule ever reaches the agent editing it.
        await _rebind_entities(
            graph_stub, project_id, sorted(_bindable_fqns(nodes)),
        )

        # 11. Cascade to direct importers (1 level deep) — only meaningful
        # for parsed languages, where an import graph exists.
        if language:
            result.cascade_files = await _run_cascade(
                graph_stub, project_id, project_path, relative_path,
                nodes, language, full_l1_meta,
            )

        logger.info(
            "Reanalysis complete: path=%s, nodes=%d, edges=%d, vectors=%d, "
            "cascade=%d, stale=%d",
            relative_path, result.nodes_stored, result.edges_stored,
            result.vectors_stored, result.cascade_files, result.stale_fqns,
        )

    except Exception:
        logger.exception("Reanalysis failed: project=%s, path=%s", project_id, relative_path)
        result.errors.append(f"Reanalysis failed for {relative_path}")
    finally:
        await close_channel_safely(graph_channel)

    return result


def _bindable_fqns(nodes: list[NodeData]) -> set[str]:
    """The FQNs whose bindings this run must re-evaluate.

    Directory nodes are deliberately excluded. The incremental path never
    deletes one — it only MERGEs it — so a directory's inbound
    APPLIES_TO/DOCUMENTS edges survive an edit and there is nothing to
    restore. Including them would be pure churn with a real cost: every file
    in a project shares the same ancestor chain up to the synthetic root, so
    concurrent per-file re-analyses would all contend for a write lock on the
    same handful of nodes, deleting and re-creating their edges on every
    keystroke. A directory that is genuinely new picks up its bindings at the
    next full-analysis rebind.
    """
    return {n.fqn for n in nodes if n.label != "Directory"}


async def _rebind_entities(
    stub: GraphServiceStub, project_id: str, fqns: list[str],
) -> None:
    """Re-attach conventions and knowledge to the entities just written.

    Best-effort: a binding failure must not fail the re-analysis that
    produced the nodes — the graph is still correct, only its rule delivery
    would lag until the next full analysis.
    """
    if not fqns:
        return
    try:
        await stub.rebind_entities(
            RebindEntitiesRequest(project_id=project_id, fqns=fqns),
        )
    except Exception:
        logger.warning(
            "Scoped rebind failed for %d entities (project %s)",
            len(fqns), project_id, exc_info=True,
        )


async def _run_cascade(
    stub: GraphServiceStub,
    project_id: str,
    project_path: Path,
    relative_path: str,
    nodes: list[NodeData],
    language: Language,
    full_l1_meta: dict[str, Any],
) -> int:
    """Re-run L2 + L3 for the direct importers of the edited module."""
    module_fqn = _extract_module_fqn(nodes)
    if not module_fqn:
        return 0

    cascade_paths = await _find_cascade_targets(stub, project_id, module_fqn)
    # Exclude the file itself from cascade.
    cascade_paths = [p for p in cascade_paths if p != relative_path]

    cascaded = 0
    for cascade_path in cascade_paths:
        cascade_file = project_path / cascade_path
        if not cascade_file.exists():
            continue
        try:
            await _reanalyze_cascade_target(
                stub, project_id, project_path,
                cascade_file, language, full_l1_meta,
            )
            cascaded += 1
        except Exception:
            logger.warning("Cascade failed for %s", cascade_path, exc_info=True)
    return cascaded


# ---------------------------------------------------------------------------
# Helpers: project resolution and language detection
# ---------------------------------------------------------------------------


async def _get_project_path(project_id: str) -> Path | None:
    """Resolve project root path from state-service."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.get_project(GetProjectRequest(id=project_id))
        if resp.project and resp.project.path:
            return Path(resp.project.path)
        return None
    except Exception:
        logger.warning("Failed to resolve project path for %s", project_id)
        return None
    finally:
        await close_channel_safely(channel)


def _detect_language(file_path: Path) -> Language | None:
    """Detect language from file extension.

    Unambiguous extensions map directly; ambiguous ones (``.h``) are resolved
    against the unambiguous source files sitting next to the edited file.
    """
    suffix = file_path.suffix
    lang = _EXT_TO_LANGUAGE.get(suffix)
    if lang is not None:
        return lang
    if suffix in AMBIGUOUS_EXTENSIONS:
        owner = resolve_ambiguous_language(suffix, _present_languages_near(file_path))
        if owner:
            try:
                return Language(owner)
            except ValueError:
                return None
    return None


def _present_languages_near(file_path: Path) -> set[str]:
    """Languages detected (by unambiguous extension) next to *file_path*."""
    present: set[str] = set()
    try:
        siblings = list(file_path.parent.iterdir())
    except OSError:
        return present
    for sib in siblings:
        lang = _EXT_TO_LANGUAGE.get(sib.suffix)
        if lang is not None:
            present.add(lang.value)
    return present


def _extract_module_fqn(nodes: list[NodeData]) -> str | None:
    """Extract the module/file FQN from L1 nodes (first module-like node)."""
    for node in nodes:
        if node.label in MODULE_LABELS:
            return node.fqn
    return None


# ---------------------------------------------------------------------------
# Helpers: Neo4j queries
# ---------------------------------------------------------------------------


#: Every node of one file, found through its project. It names `:Entity`, so the planner seeks
#: the project index instead of walking the store, and it states what it will not touch:
#: `:Entity` is on every node, governed ones included, and the Query RPC's plan guard refuses a
#: scan of it that does not say so (AF-240). The unlabelled query it replaces planned as an
#: AllNodesScan and was refused on every per-file reanalysis in production — 52 of 52 on
#: 2026-09-14 — so no edit a hook reported there ever reached the graph.
_FILE_ENTITY_FQNS_CYPHER = (
    "MATCH (n:Entity {project_id: $pid}) "
    "WHERE (n.file_path = $path "
    "       OR (n:File AND n.path = $path) "
    "       OR (n:CodeModule AND n.path = $path)) "
    f"  AND {governed_exclusion('n')} "
    "RETURN n.fqn AS fqn"
)

#: What `_cleanup_file_nodes` deletes, one statement per constant, so a walk of this tree reads
#: exactly the text each call site sends.
# Runs on every edit the hooks report while the stand's switch lets them through
# (`AI_COUNCIL_AUTO_REANALYSIS_ENABLED`, off by default). `:Entity` is the index key (`Entity(project_id)`); the label
# disjunction alone planned as a union scan of every Class, Function and Endpoint in the store.
_DELETE_FILE_CODE_ENTITIES_CYPHER = (
    "MATCH (n:Entity {project_id: $pid, file_path: $path}) "
    "WHERE (n:Class OR n:Function OR n:Endpoint) "
    f"AND {governed_exclusion('n')} "
    "DETACH DELETE n"
)
# The same for the file's modules: `(n:CodeModule)` narrowed by project planned as a scan of every
# module in the store, 798 981 on the stand (knowledge/note/83f3560a763344c9a3338c5735aff572).
_DELETE_FILE_MODULES_CYPHER = (
    f"{project_scope_match('n', CODE_MODULE_MARKER)}"
    f"AND n.path = $path AND {governed_exclusion('n')} "
    "DETACH DELETE n"
)
_DELETE_FILE_NODE_CYPHER = (
    "MATCH (n:File {project_id: $pid, path: $path}) USING INDEX n:File(project_id, path) "
    "DETACH DELETE n"
)


async def _get_file_entity_fqns(
    stub: GraphServiceStub, project_id: str, relative_path: str,
) -> set[str]:
    """Query existing entity FQNs associated with a file."""
    resp = await stub.query(QueryRequest(
        cypher=_FILE_ENTITY_FQNS_CYPHER,
        parameters={"pid": project_id, "path": relative_path},
        project_id=project_id,
    ))
    return {row["fqn"] for row in query_rows(resp) if row.get("fqn")}


async def _cleanup_file_nodes(
    stub: GraphServiceStub,
    project_id: str,
    relative_path: str,
    *,
    drop_file_node: bool,
) -> None:
    """Delete the nodes of a file that this run will re-emit.

    Classes, Functions, Endpoints and Module nodes are rebuilt from scratch
    on every re-analysis, so they are deleted first; the edges that hang off
    them (DEFINES, MAPPED_TO, IMPORTS) die with them and are re-created.

    The ``:File`` node is deliberately NOT among them while the file still
    exists. It is identified by its path — a stable identity across edits —
    and it is what conventions (APPLIES_TO) and knowledge (DOCUMENTS) point
    AT. ``DETACH DELETE`` would sever those inbound edges, silently unbinding
    every rule from the very file being edited; a MERGE-based upsert refreshes
    its properties in place instead. (The full-analysis path learned the same
    lesson — see ``storage._sweep_layer_nodes``, "M15".)

    Only a genuine deletion (``drop_file_node=True``) removes it: the file is
    gone, so its entity must go too, parser or not.

    Package/Directory nodes are never deleted — they may contain other files
    and are safe to update via MERGE.
    """
    parameters = {"pid": project_id, "path": relative_path}
    # One call per statement, each naming its constant. A loop over a list of Cypher texts is a
    # call site no walk of this tree can read, so the gate that asks a real planner about every
    # Query RPC site would have to take these three on trust.
    await stub.query(QueryRequest(
        cypher=_DELETE_FILE_CODE_ENTITIES_CYPHER,
        parameters=parameters,
        project_id=project_id,
        write=True,
    ))
    await stub.query(QueryRequest(
        cypher=_DELETE_FILE_MODULES_CYPHER,
        parameters=parameters,
        project_id=project_id,
        write=True,
    ))
    if drop_file_node:
        await stub.query(QueryRequest(
            cypher=_DELETE_FILE_NODE_CYPHER,
            parameters=parameters,
            project_id=project_id,
            write=True,
        ))


async def _load_l1_metadata(
    stub: GraphServiceStub, project_id: str, language: Language,
) -> dict[str, Any]:
    """Load L1_structure LayerMetadata from Neo4j.

    The metadata contains ``module_fqns`` and ``package_fqns`` dicts needed
    for cross-reference resolution in L2/L3.

    Multi-language projects namespace metadata by language name; single-language
    projects store it flat.
    """
    resp = await stub.query(QueryRequest(
        cypher="""
            MATCH (n:LayerMetadata {project_id: $pid, layer: 'L1_structure'})
            RETURN n.metadata_json AS metadata_json
        """,
        parameters={"pid": project_id},
        project_id=project_id,
    ))
    rows = query_rows(resp)
    if not rows:
        return {}
    return l1_metadata_for(json.loads(rows[0].get("metadata_json") or "{}"), language)


def l1_metadata_for(metadata: dict[str, Any], language: Language) -> dict[str, Any]:
    """One language's part of the L1 metadata a full run stored: namespaced by language when the
    project has several, flat when it has one (`runner._merge_layer_results`)."""
    part = metadata.get(language.value)
    return part if isinstance(part, dict) else metadata


#: Direct importers of a module. `:Entity` on the imported end is what lets the planner seek the
#: module by its fqn: unlabelled, the query read every `IMPORTS` relationship in the store and
#: filtered (269 037 on production, 2026-09-15) on every cascade of every per-file reanalysis.
#: Every node carries `:Entity`, so the label narrows nothing — and a lookup through `:Entity`
#: must say which governed labels it will not reach, or the Query RPC refuses it (AF-240).
_CASCADE_TARGETS_CYPHER = (
    "MATCH (src)-[:IMPORTS]->(m:Entity {fqn: $fqn, project_id: $pid}) "
    f"WHERE src.project_id = $pid AND src.path IS NOT NULL AND {governed_exclusion('m')} "
    "RETURN DISTINCT src.path AS path"
)


async def _find_cascade_targets(
    stub: GraphServiceStub, project_id: str, module_fqn: str,
) -> list[str]:
    """Find files that directly import from the given module.

    Returns relative file paths of direct importers.
    """
    resp = await stub.query(QueryRequest(
        cypher=_CASCADE_TARGETS_CYPHER,
        parameters={"fqn": module_fqn, "pid": project_id},
        project_id=project_id,
    ))
    return [row["path"] for row in query_rows(resp) if row.get("path")]


# ---------------------------------------------------------------------------
# Plugin execution
# ---------------------------------------------------------------------------


def _first_non_none(results: list[object]) -> AnalysisResult | None:
    """Return the first non-None AnalysisResult from pluggy hook results."""
    for r in results:
        if r is not None and isinstance(r, AnalysisResult):
            return r
    return None


def _file_scope(project_path: Path, file_path: Path) -> AffectedScope:
    """Marks a context as one file's: no plugin emits a project-wide aggregate from it (M15).

    An L2 coupling emitter handed a single file without this counts a package's coupling from that
    file alone, and the store writes the count over the full run's.
    """
    try:
        rel_path = str(file_path.relative_to(project_path))
    except ValueError:
        rel_path = str(file_path)
    return AffectedScope(
        changed_file_paths=frozenset({rel_path}),
        changed_module_fqns=frozenset(),
        changed_package_fqns=frozenset(),
        affected_class_fqns=frozenset(),
        affected_function_fqns=frozenset(),
        structural_change=False,
    )


def _with_own_l1(stored: dict[str, Any], own: AnalysisResult | None) -> dict[str, Any]:
    """The project's stored L1 metadata, with one file's own mappings laid over it.

    The stored metadata is what the last full analysis saw, so a file created since is in none of
    its maps, and the L3 of every language looks a file up in one (`module_fqns`, `file_fqns`, ...).
    Every dict the file's own L1 produced overrides the stale entries, and a key the stored
    metadata lacks is taken whole. Merging a named pair of keys lost every new file in the five
    languages that look it up in `file_fqns`: it came back with no class and no function.
    """
    merged = dict(stored)
    if own is None or not own.metadata:
        return merged
    for key, value in own.metadata.items():
        kept = merged.get(key)
        if isinstance(value, dict) and isinstance(kept, dict):
            merged[key] = {**kept, **value}
        elif key not in merged:
            merged[key] = value
    return merged


async def _run_plugins_for_file(
    project_id: str,
    project_path: Path,
    file_path: Path,
    language: Language,
    full_l1_meta: dict[str, Any],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Run L1 + L2 + L3 + L6 plugins for a single file.

    Returns combined (nodes, edges) from all layers.
    """
    pm = create_plugin_manager()
    all_nodes: list[NodeData] = []
    all_edges: list[EdgeData] = []
    file_scope = _file_scope(project_path, file_path)

    # L1: Structure
    l1_context = AnalysisContext(
        project_id=project_id,
        project_path=project_path,
        language=language,
        files=[file_path],
        previous_results={},
        affected_scope=file_scope,
    )
    l1_results = await asyncio.to_thread(pm.hook.analyze_structure, context=l1_context)
    l1 = _first_non_none(l1_results)
    if l1:
        all_nodes.extend(l1.nodes)
        all_edges.extend(l1.edges)

    augmented_meta = _with_own_l1(full_l1_meta, l1)

    augmented_l1 = AnalysisResult(
        layer="L1_structure",
        language=language,
        nodes=l1.nodes if l1 else [],
        edges=l1.edges if l1 else [],
        metadata=augmented_meta,
    )

    # L3: Metrics
    l3_context = AnalysisContext(
        project_id=project_id,
        project_path=project_path,
        language=language,
        files=[file_path],
        previous_results={"L1_structure": augmented_l1},
        affected_scope=file_scope,
    )
    l3_results = await asyncio.to_thread(pm.hook.compute_metrics, context=l3_context)
    l3 = _first_non_none(l3_results)
    if l3:
        all_nodes.extend(l3.nodes)
        all_edges.extend(l3.edges)

    # L2: Dependencies
    l2_context = AnalysisContext(
        project_id=project_id,
        project_path=project_path,
        language=language,
        files=[file_path],
        previous_results={"L1_structure": augmented_l1},
        affected_scope=file_scope,
    )
    l2_results = await asyncio.to_thread(
        pm.hook.analyze_dependencies, context=l2_context,
    )
    l2 = _first_non_none(l2_results)
    if l2:
        all_nodes.extend(l2.nodes)
        all_edges.extend(l2.edges)

    # L6: Conventions
    l6_previous = {"L1_structure": augmented_l1}
    if l3:
        l6_previous["L3_metrics"] = l3
    l6_context = AnalysisContext(
        project_id=project_id,
        project_path=project_path,
        language=language,
        files=[file_path],
        previous_results=l6_previous,
        affected_scope=file_scope,
    )
    l6_results = await asyncio.to_thread(
        pm.hook.check_conventions, context=l6_context,
    )
    l6 = _first_non_none(l6_results)
    if l6:
        all_nodes.extend(l6.nodes)
        all_edges.extend(l6.edges)

    return all_nodes, all_edges


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


async def _delete_vectors_for_old_fqns(old_fqns: set[str]) -> None:
    """Delete Qdrant vectors for old FQNs before Neo4j node cleanup.

    Since we don't know which label each FQN had, we generate point IDs for
    ALL vectorizable labels.  Deleting non-existent IDs is a Qdrant no-op.

    Failures are logged as warnings and never raised — vector cleanup must
    not block the main reanalysis flow.
    """
    if not old_fqns:
        return

    # Group point IDs by collection
    collections: dict[str, list[str]] = {}
    for fqn in old_fqns:
        for label, collection in LABEL_TO_COLLECTION.items():
            point_id = analysis_point_id(fqn, label)
            collections.setdefault(collection, []).append(point_id)

    if not collections:
        return

    stub, channel = create_stub(VectorServiceStub, settings.vector_service_host)
    try:
        for collection_name, point_ids in collections.items():
            try:
                await stub.delete_points(DeletePointsRequest(
                    collection_name=collection_name,
                    point_ids=point_ids,
                ))
                logger.debug(
                    "Deleted %d vector candidates from '%s'",
                    len(point_ids), collection_name,
                )
            except Exception:
                logger.warning(
                    "Failed to delete vectors from '%s'",
                    collection_name, exc_info=True,
                )
    finally:
        await close_channel_safely(channel)


async def _store_graph_results(
    stub: GraphServiceStub,
    project_id: str,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> tuple[int, int]:
    """Store nodes and edges in Neo4j via batch upsert (MERGE), one row per entity.

    The rows come from the file's inventory and several layers, and one entity arrives from more
    than one of them (a file from the inventory and L3, a class from L3 and L6); `fold_rows` folds
    them the way the full run's own merge does, later layers winning per property. Returns what
    was sent after the fold.
    """
    nodes, edges = fold_rows(nodes, edges)
    if not nodes and not edges:
        return 0, 0

    async def _send_nodes(chunk: Sequence[NodeData]) -> None:
        await upsert_rows(stub, nodes=[node_row(n, project_id) for n in chunk])

    async def _send_edges(chunk: Sequence[EdgeData]) -> None:
        await upsert_rows(stub, edges=[edge_row(e) for e in chunk])

    # Sequential in both cases: concurrent edge MERGEs deadlock when batches
    # touch the same nodes. Sizing is ``send_in_batches``'s business.
    await send_in_batches(nodes, _send_nodes, what="reanalyze/nodes")
    await send_in_batches(edges, _send_edges, what="reanalyze/edges")

    return len(nodes), len(edges)


async def _store_vector_results(
    project_id: str, nodes: list[NodeData],
) -> int:
    """Store vectorizable nodes in Qdrant."""
    collections: dict[str, list[VectorPoint]] = {}
    for node in nodes:
        if node.label not in VECTORIZABLE_LABELS:
            continue
        collection = LABEL_TO_COLLECTION.get(node.label)
        if not collection:
            continue
        # Same three steps as the full-sync writer, in the same order: cap, hash the capped
        # text, stamp it. `content_hash` was missing here (AF-224), so every point this
        # incremental path wrote looked hash-less — which the readers of hashes are required
        # to treat as stale, guaranteeing a re-embed of work that had just been done.
        text = cap_embedding_text(node_to_text(node), collection)
        point_id = analysis_point_id(node.fqn, node.label)
        metadata = stringify_properties(node.properties)
        metadata["project_id"] = project_id
        metadata["label"] = node.label
        metadata["content_hash"] = embedding_text_hash(text, collection)
        point = VectorPoint(
            id=point_id,
            fqn=Fqn(value=node.fqn),
            text=text,
            metadata=metadata,
        )
        collections.setdefault(collection, []).append(point)

    if not collections:
        return 0

    stub, channel = create_stub(VectorServiceStub, settings.vector_service_host)
    total = 0
    try:
        for collection_name, points in collections.items():
            for i in range(0, len(points), VECTOR_BATCH_SIZE):
                batch = points[i : i + VECTOR_BATCH_SIZE]
                try:
                    await stub.upsert(UpsertRequest(
                        collection_name=collection_name,
                        points=batch,
                    ))
                    total += len(batch)
                except Exception:
                    logger.warning(
                        "Vector upsert failed for %s", collection_name, exc_info=True,
                    )
        return total
    finally:
        await close_channel_safely(channel)


# ---------------------------------------------------------------------------
# Cascade
# ---------------------------------------------------------------------------


async def _reanalyze_cascade_target(
    graph_stub: GraphServiceStub,
    project_id: str,
    project_path: Path,
    file_path: Path,
    language: Language,
    full_l1_meta: dict[str, Any],
) -> None:
    """Re-run L2 + L3 for a cascade target (no further cascade).

    Only refreshes imports and metrics — structure (L1) is assumed stable
    since the file itself was not edited.
    """
    relative_path = str(file_path.relative_to(project_path))
    logger.info("Cascade re-analysis: %s", relative_path)

    target_lang = _detect_language(file_path)
    if not target_lang:
        return

    pm = create_plugin_manager()
    file_scope = _file_scope(project_path, file_path)

    # The file's own L1 is run for its mappings only — its structure nodes are not re-stored.
    own_l1 = _first_non_none(await asyncio.to_thread(
        pm.hook.analyze_structure,
        context=AnalysisContext(
            project_id=project_id,
            project_path=project_path,
            language=target_lang,
            files=[file_path],
            previous_results={},
            affected_scope=file_scope,
        ),
    ))
    augmented_l1 = AnalysisResult(
        layer="L1_structure",
        language=target_lang,
        nodes=[],
        edges=[],
        metadata=_with_own_l1(full_l1_meta, own_l1),
    )

    # L3 first (so L2 edges connect correctly).
    l3_context = AnalysisContext(
        project_id=project_id,
        project_path=project_path,
        language=target_lang,
        files=[file_path],
        previous_results={"L1_structure": augmented_l1},
        affected_scope=file_scope,
    )
    l3_results = await asyncio.to_thread(pm.hook.compute_metrics, context=l3_context)
    l3 = _first_non_none(l3_results)

    # L2: Dependencies.
    l2_context = AnalysisContext(
        project_id=project_id,
        project_path=project_path,
        language=target_lang,
        files=[file_path],
        previous_results={"L1_structure": augmented_l1},
        affected_scope=file_scope,
    )
    l2_results = await asyncio.to_thread(
        pm.hook.analyze_dependencies, context=l2_context,
    )
    l2 = _first_non_none(l2_results)

    # Collect results and store.
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    if l3:
        nodes.extend(l3.nodes)
        edges.extend(l3.edges)
    if l2:
        nodes.extend(l2.nodes)
        edges.extend(l2.edges)

    if nodes or edges:
        # Clean up old L3 entities for this cascade target file.
        await stub_cleanup_l3_for_file(graph_stub, project_id, relative_path)
        await _store_graph_results(graph_stub, project_id, nodes, edges)
        await _store_vector_results(project_id, nodes)
        # A cascade target's classes and functions were just DETACH DELETEd and
        # re-created, so their inbound APPLIES_TO/DOCUMENTS edges died with
        # them — exactly as for the edited file itself. Without this, every
        # edit to a widely-imported module would quietly strip the bindings of
        # all its importers, eroding them across the project between full
        # analyses.
        await _rebind_entities(
            graph_stub, project_id, sorted(_bindable_fqns(nodes)),
        )
        logger.info(
            "Cascade stored: path=%s, nodes=%d, edges=%d",
            relative_path, len(nodes), len(edges),
        )


async def stub_cleanup_l3_for_file(
    stub: GraphServiceStub, project_id: str, relative_path: str,
) -> None:
    """Delete L3 entities (Class, Function, Endpoint) for a cascade target file.

    Does NOT delete File or Module nodes (those belong to L1 which is not re-run
    for cascade targets).
    """
    await stub.query(QueryRequest(
        cypher=_DELETE_FILE_CODE_ENTITIES_CYPHER,
        parameters={"pid": project_id, "path": relative_path},
        project_id=project_id,
        write=True,
    ))
