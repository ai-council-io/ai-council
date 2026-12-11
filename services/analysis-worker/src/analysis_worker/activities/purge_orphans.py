"""Orphan purge helper for the analysis pipeline.

Runs before every analysis (full and incremental) to enforce the graph
invariant: no node may reference a ``file_path`` or ``path`` that no
longer exists on disk. Without this step, deleting a file from the
project tree would leave stale smells, summaries, and aggregate metrics
in Neo4j indefinitely.

Responsibilities
----------------
1. Walk the project root (``walk_all_files`` — same helper L1 uses) and
   produce the authoritative list of project-relative source paths, plus
   the directory set L1 would create (``derive_directory_paths``, shared so
   the scan and the purge cannot disagree).
2. Call :rpc:`GraphService.PurgeOrphanedNodes` with both lists — a single
   batched RPC.
3. Forward every ``(fqn, label)`` pair returned by graph-service to
   :rpc:`VectorService.DeletePoints` so Qdrant stays consistent. This is
   best-effort; failures are logged but never raised (graph invariant is
   the primary goal — Qdrant is eventually consistent).

This helper is called synchronously from ``run_full_analysis`` and is
intentionally **not** a separate Temporal activity — one batched purge
per run is cheap enough to inline.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    PurgeOrphanedNodesRequest,
    PurgeOrphanedNodesResponse,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsRequest,
    VectorServiceStub,
)
from ai_council_shared.file_discovery import (
    derive_directory_paths,
    detect_repo_dirs,
    walk_all_files,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.vector_point_ids import analysis_point_id
from grpclib.client import Channel

from analysis_worker.config import settings
from analysis_worker.storage import LABEL_TO_COLLECTION

logger = logging.getLogger(__name__)


@dataclass
class PurgeOrphansActivityStats:
    """Analysis-worker view of purge results.

    Mirrors :class:`graph_service.domain.purge.PurgeOrphansStats` but
    decoupled from the graph-service import path — analysis-worker must
    not reach into graph-service internals.
    """

    files_deleted: int = 0
    modules_deleted: int = 0
    classes_deleted: int = 0
    functions_deleted: int = 0
    smells_deleted: int = 0
    packages_deleted: int = 0
    arch_groups_deleted: int = 0
    directories_deleted: int = 0
    vectors_deleted: int = 0
    deleted_fqns: list[str] = field(default_factory=list)

    def total(self) -> int:
        return (
            self.files_deleted
            + self.modules_deleted
            + self.classes_deleted
            + self.functions_deleted
            + self.smells_deleted
            + self.packages_deleted
            + self.arch_groups_deleted
            + self.directories_deleted
        )


def _open_graph_stub() -> tuple[GraphServiceStub, Channel]:
    """Open a gRPC channel to graph-service via the shared factory."""
    return create_stub(GraphServiceStub, settings.graph_service_host)


def _open_vector_stub() -> tuple[VectorServiceStub, Channel]:
    """Open a gRPC channel to vector-service via the shared factory."""
    return create_stub(VectorServiceStub, settings.vector_service_host)


async def purge_orphaned_file_nodes(
    project_id: str,
    project_root: str,
) -> PurgeOrphansActivityStats:
    """Walk the filesystem and purge stale graph/Qdrant entries.

    Args:
        project_id: Project identifier — scopes the purge.
        project_root: Absolute path to the project root.

    Returns:
        :class:`PurgeOrphansActivityStats` with per-label counters and
        the list of FQNs removed.
    """
    root = Path(project_root)
    existing_paths = _collect_relative_paths(root)
    existing_dirs = _collect_directory_paths(root, existing_paths)

    response = await _invoke_graph_purge(project_id, existing_paths, existing_dirs)

    stats = PurgeOrphansActivityStats(
        files_deleted=response.files_deleted,
        modules_deleted=response.modules_deleted,
        classes_deleted=response.classes_deleted,
        functions_deleted=response.functions_deleted,
        smells_deleted=response.smells_deleted,
        packages_deleted=response.packages_deleted,
        arch_groups_deleted=response.arch_groups_deleted,
        directories_deleted=response.directories_deleted,
        deleted_fqns=list(response.deleted_fqns),
    )

    if response.deleted_fqns:
        stats.vectors_deleted = await _delete_orphan_vectors(
            list(zip(response.deleted_fqns, response.deleted_labels, strict=False)),
        )

    logger.info(
        "Orphan purge: project=%s, files=%d, modules=%d, classes=%d, "
        "functions=%d, smells=%d, packages=%d, arch_groups=%d, "
        "directories=%d, vectors=%d",
        project_id, stats.files_deleted, stats.modules_deleted,
        stats.classes_deleted, stats.functions_deleted,
        stats.smells_deleted, stats.packages_deleted,
        stats.arch_groups_deleted, stats.directories_deleted,
        stats.vectors_deleted,
    )
    return stats


def _collect_relative_paths(root: Path) -> list[str]:
    """Return all project files as paths relative to *root*."""
    try:
        abs_paths = walk_all_files(root)
    except FileNotFoundError:
        logger.warning("Project root does not exist: %s", root)
        return []
    rel: list[str] = []
    for p in abs_paths:
        try:
            rel.append(str(p.relative_to(root)))
        except ValueError:
            # A symlink or other edge case — skip rather than poisoning the set.
            continue
    return rel


def _collect_directory_paths(root: Path, relative_files: list[str]) -> list[str]:
    """Directory paths the L1 scan would create for this tree.

    Empty when the root is missing — an absent tree offers no directory
    truth, and graph-service must skip the directory pass rather than wipe
    every ``Directory`` node.
    """
    if not root.is_dir():
        return []
    return sorted(derive_directory_paths(relative_files, detect_repo_dirs(root)))


async def _invoke_graph_purge(
    project_id: str,
    existing_file_paths: list[str],
    existing_dir_paths: list[str],
) -> PurgeOrphanedNodesResponse:
    """Call graph-service.PurgeOrphanedNodes and return the response."""
    stub, channel = _open_graph_stub()
    try:
        return await stub.purge_orphaned_nodes(
            PurgeOrphanedNodesRequest(
                project_id=project_id,
                existing_file_paths=existing_file_paths,
                existing_dir_paths=existing_dir_paths,
            ),
        )
    finally:
        await close_channel_safely(channel)


async def _delete_orphan_vectors(
    fqn_label_pairs: list[tuple[str, str]],
) -> int:
    """Issue best-effort Qdrant ``DeletePoints`` for every purged node.

    Qdrant points are keyed by ``hash(fqn + label)`` — the same helper
    used by the storage layer. Labels not in ``LABEL_TO_COLLECTION`` are
    silently skipped (non-vectorized labels like ``Package``).

    Any failure is logged and suppressed: vector cleanup must never block
    graph consistency, which has already been committed at this point.
    """
    by_collection: dict[str, list[str]] = {}
    for fqn, label in fqn_label_pairs:
        if not fqn or not label:
            continue
        collection = LABEL_TO_COLLECTION.get(label)
        if collection is None:
            continue
        point_id = analysis_point_id(fqn, label)
        by_collection.setdefault(collection, []).append(point_id)

    if not by_collection:
        return 0

    stub, channel = _open_vector_stub()
    deleted = 0
    try:
        for collection_name, point_ids in by_collection.items():
            try:
                resp = await stub.delete_points(
                    DeletePointsRequest(
                        collection_name=collection_name,
                        point_ids=point_ids,
                    ),
                )
                deleted += getattr(resp, "deleted_count", 0) or len(point_ids)
                logger.info(
                    "Purge: deleted %d orphan vectors from '%s'",
                    len(point_ids), collection_name,
                )
            except Exception:
                logger.warning(
                    "Purge: failed to delete %d orphan vectors from '%s' "
                    "(best-effort; graph already purged)",
                    len(point_ids), collection_name,
                    exc_info=True,
                )
    finally:
        await close_channel_safely(channel)
    return deleted
