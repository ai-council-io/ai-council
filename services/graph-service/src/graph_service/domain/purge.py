"""Purge orphaned nodes — graph self-healing primitive.

The invariant enforced here: no node in Neo4j may reference a ``file_path``
(or, for File/Module-like labels, ``path``) that is not present in the
authoritative filesystem walk passed in by ``analysis-worker``.

Scope:
  * File-like labels (``File``, ``PythonModule``, ``TSModule``, ``PHPFile``)
    whose ``path`` is not authoritative are removed.
  * Code labels (``Class``, ``Function``) whose ``file_path`` is not
    authoritative are removed.
  * Smell labels (``ArchSmell``, ``CodeSmell``) whose ``file_path`` is not
    authoritative are removed.
  * ``Directory`` nodes whose ``path`` is not in the authoritative directory
    set are removed. The criterion is emphatically NOT "has no children": a
    just-cloned empty repository legitimately has none, and the L1 scan
    materialises its directory on purpose. Without this pass a repository
    removed from the project keeps its ``is_repository`` directory node
    forever and keeps surfacing as a phantom ``Repository`` in the tree,
    breadcrumb, search and overview stats (``node_type_expr``).
  * ``Package`` / ``ArchGroup`` nodes with zero remaining ``CONTAINS``
    children are then removed iteratively until a fixpoint is reached —
    otherwise aggregate smells would stick forever.

Queries are always filtered by ``project_id`` to guarantee project
isolation — purging project A must never touch project B.

Deletes are batched (≤ 5000 rows per transaction) by delegating to the
same pattern used in ``repository.delete_project_data``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.graph_labels import node_type_expr, project_scope_match, repository_flag

from graph_service.labels import MODULE_LABELS, PACKAGE_LABELS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Query constants — tagged with sentinel tokens so repositories using the
# generic ``query`` RPC can identify which operation is running.
# ---------------------------------------------------------------------------

# Sentinel tokens are kept as plain comments so Cypher remains valid while
# still letting tests / fake repositories dispatch on the query string.
#
# The reported ``label`` is the node's type as ``node_type_expr`` reads it — every
# marker excluded, from the registry. A marker left in makes the pick
# order-dependent: Neo4j lists ``labels()`` by label-token id, so a marker whose
# token was created early reads first. Twice here with a list typed in this file:
# ``Finding``, the ADR-040 co-marker every smell carries, under-counted
# ``smells_deleted``; then ``BaseEntity`` (ADR-185), whose token a fresh store
# creates at bootstrap, before the types analysis writes later. Measured
# 2026-09-30 on such a store: ``deleted_labels=['File', 'BaseEntity',
# 'BaseEntity', 'BaseEntity', 'ArchGroup']`` for a file and three packages — no
# counter moved, and analysis-worker, which maps the label to a vector
# collection, kept the deleted code's vectors in Qdrant.
#
# Every statement finds the project's nodes through `Entity(project_id)`
# (`project_scope_match`), the one index a project has. Written as
# `MATCH (n {project_id: $pid}) WHERE n:File OR …` they planned as one scan per
# label over every project of the store: measured 2026-10-23 on the stand
# (6.3 M nodes), 63 s for keycloak-bench and 64 s for a project of six files,
# so an analysis' purge outran the caller's 120 s deadline as the store grew,
# whatever the project held. Through the index: 0.66 s and 1 ms.

DELETE_ORPHAN_FILE_LIKE_CYPHER = """
// DELETE_ORPHAN_FILE_LIKE
""" + project_scope_match("n", None) + """
AND (
      (
        (n:File OR n:CodeModule)
        AND n.path IS NOT NULL
        AND NOT n.path IN $paths
      )
   OR (
        (n:Class OR n:Function OR n:ArchSmell OR n:CodeSmell)
        AND n.file_path IS NOT NULL
        AND NOT n.file_path IN $paths
      )
    )
WITH n LIMIT $batch_size
WITH n, """ + node_type_expr("n") + """ AS label, n.fqn AS fqn
DETACH DELETE n
RETURN fqn, label
"""

DELETE_ORPHAN_DIRECTORIES_CYPHER = """
// DELETE_ORPHAN_DIRECTORIES
""" + project_scope_match("d", "Directory") + """
AND d.path IS NOT NULL AND NOT d.path IN $dir_paths
WITH d LIMIT $batch_size
WITH d, d.fqn AS fqn, 'Directory' AS label
DETACH DELETE d
RETURN fqn, label
"""

DELETE_ORPHAN_PACKAGES_CYPHER = """
// DELETE_ORPHAN_PACKAGES
""" + project_scope_match("p", "CodePackage") + """
  AND NOT EXISTS {
        MATCH (p)-[:CONTAINS]->(child)
        WHERE child.project_id = $pid
      }
WITH p LIMIT $batch_size
WITH p, """ + node_type_expr("p") + """ AS label, p.fqn AS fqn
DETACH DELETE p
RETURN fqn, label
"""

# ArchGroup membership is (member)-[:BELONGS_TO]->(group) — groups have NO
# outgoing CONTAINS (the graph schema, `knowledge/note/1149a495468347efa78da9a106d06e8a`). The previous
# CONTAINS-based criterion matched EVERY group, so each pre-analysis purge deleted all ArchGroups and
# they only survived when L4 happened to re-create them right after (M16).
DELETE_ORPHAN_ARCH_GROUPS_CYPHER = """
// DELETE_ORPHAN_ARCH_GROUPS
""" + project_scope_match("g", "ArchGroup") + """
AND NOT EXISTS {
        MATCH (child)-[:BELONGS_TO]->(g)
        WHERE child.project_id = $pid
      }
WITH g LIMIT $batch_size
WITH g, g.fqn AS fqn, 'ArchGroup' AS label
DETACH DELETE g
RETURN fqn, label
"""


# --- ADR-046 purge invariant guard queries ---------------------------------

COUNT_PATH_BEARING_CYPHER = """
// COUNT_PATH_BEARING
""" + project_scope_match("n", None) + """
AND (((n:File OR n:CodeModule) AND n.path IS NOT NULL)
   OR ((n:Class OR n:Function OR n:ArchSmell OR n:CodeSmell)
       AND n.file_path IS NOT NULL))
RETURN count(n) AS c
"""

# The flag arrives as the STRING "true"; `repository_flag` reads every spelling.
# Compared with the boolean `true` this matched nothing, and guard 2 below never
# fired: a walk from inside one repository deleted every other one's nodes.
LIST_REPOSITORY_DIRS_CYPHER = """
// LIST_REPOSITORY_DIRS
""" + project_scope_match("d", "Directory") + "AND " + repository_flag("d") + """
RETURN d.path AS path
"""


_BATCH_SIZE = 5000

# Primary labels we report counts for.
_FILE_LABEL = "File"
_MODULE_LABELS = MODULE_LABELS
_CLASS_LABEL = "Class"
_FUNCTION_LABEL = "Function"
_SMELL_LABELS = frozenset({"ArchSmell", "CodeSmell"})
_PACKAGE_LABELS = PACKAGE_LABELS
_ARCH_GROUP_LABEL = "ArchGroup"
_DIRECTORY_LABEL = "Directory"


@dataclass
class PurgeOrphansStats:
    """Per-label purge counters plus the FQNs that were removed.

    The ``deleted_fqns`` list is forwarded to ``vector-service`` so that
    Qdrant points orphaned by the graph purge can be dropped in the same
    cycle — keeping both stores in sync with the filesystem.
    """

    files_deleted: int = 0
    modules_deleted: int = 0
    classes_deleted: int = 0
    functions_deleted: int = 0
    smells_deleted: int = 0
    packages_deleted: int = 0
    arch_groups_deleted: int = 0
    directories_deleted: int = 0
    deleted_fqns: list[str] = field(default_factory=list)
    deleted_labels: list[str] = field(default_factory=list)
    # ADR-046 purge invariant: non-empty when the purge was REFUSED because
    # the offered path set looked like a partial/broken root (see guards in
    # ``purge_orphaned_nodes``). Counters are all zero in that case.
    skipped_reason: str = ""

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


async def purge_orphaned_nodes(
    repo: Any,  # noqa: ANN401 — Neo4jRepository or mock with .query
    project_id: str,
    existing_file_paths: list[str],
    existing_dir_paths: list[str] | None = None,
) -> PurgeOrphansStats:
    """Delete orphaned nodes from the graph for *project_id*.

    Args:
        repo: Object exposing ``async def query(cypher, **params)``.
        project_id: Project scope — all queries are filtered by it.
        existing_file_paths: Authoritative list of filesystem-relative
            source file paths. Any file-backed node whose path is not in
            this set is considered orphaned.
        existing_dir_paths: Authoritative directory paths, exactly as
            ``ai_council_shared.file_discovery.derive_directory_paths``
            computes them for the L1 scan. ``Directory`` nodes outside this
            set are orphans. ``None``/empty skips the directory pass — a
            caller that offers no directory truth must not be allowed to
            wipe the tree.

    Returns:
        :class:`PurgeOrphansStats` with per-label counters and the list
        of FQNs removed across all passes. When the offered path set
        fails the ADR-046 partial-root guards, nothing is deleted and
        ``skipped_reason`` explains why.
    """
    stats = PurgeOrphansStats()

    # --- ADR-046 purge invariant guards -----------------------------------
    # The purge interprets ``existing_file_paths`` as THE COMPLETE project
    # walk. Two situations where that is provably not true:
    #
    # 1. EMPTY set while the graph still has path-bearing nodes. A wiped or
    #    unmounted clones volume (or a walk against a missing root) must not
    #    wipe the whole project graph — genuine project teardown goes through
    #    ``DeleteProjectData``. The cost of refusing is a lingering stale
    #    graph on a genuinely emptied tree, which the next real analysis
    #    rebuilds anyway.
    # 2. A MULTI-REPO project (≥2 Repository-marked top-level dirs, M2.4)
    #    whose offered set contains NO path under ANY known repo prefix —
    #    the walk ran from a repo SUBDIRECTORY (unprefixed paths), and
    #    treating it as authoritative would cross-delete every repo's data.
    #    Removing SOME repos stays allowed: the remaining repos' prefixes
    #    are present, so the removed repo's nodes purge normally.
    if not existing_file_paths:
        rows = await repo.query(COUNT_PATH_BEARING_CYPHER, pid=project_id)
        existing_count = int(rows[0].get("c", 0)) if rows else 0
        if existing_count > 0:
            stats.skipped_reason = (
                f"empty path set offered while {existing_count} path-bearing "
                "nodes exist — refusing full-graph wipe (ADR-046 guard)"
            )
            logger.warning(
                "purge_orphaned_nodes: project=%s SKIPPED — %s",
                project_id, stats.skipped_reason,
            )
            return stats
    else:
        rows = await repo.query(LIST_REPOSITORY_DIRS_CYPHER, pid=project_id)
        repo_prefixes = [str(r.get("path", "")) for r in rows if r.get("path")]
        if len(repo_prefixes) >= 2:
            covered = any(
                p.startswith(prefix + "/")
                for prefix in repo_prefixes
                for p in existing_file_paths
            )
            if not covered:
                stats.skipped_reason = (
                    "offered path set covers none of the project's "
                    f"{len(repo_prefixes)} known repositories — walk looks "
                    "like a repo subdirectory, not the project root "
                    "(ADR-046 guard)"
                )
                logger.warning(
                    "purge_orphaned_nodes: project=%s SKIPPED — %s",
                    project_id, stats.skipped_reason,
                )
                return stats

    # --- Pass 1: file-backed nodes (batched until empty) -----------------
    while True:
        rows = await repo.query(
            DELETE_ORPHAN_FILE_LIKE_CYPHER,
            pid=project_id,
            paths=list(existing_file_paths),
            batch_size=_BATCH_SIZE,
        )
        if not rows:
            break
        _accumulate_rows(stats, rows)
        if len(rows) < _BATCH_SIZE:
            break

    # --- Pass 2: orphan directories (batched until empty) ----------------
    # Runs AFTER the file pass so a directory losing its last file in this
    # same cycle is evaluated against the filesystem truth, not against
    # leftover children. An empty ``existing_dir_paths`` means the caller
    # offered no directory truth (older worker, or a walk that failed) —
    # skip rather than delete every Directory in the project.
    if existing_dir_paths:
        while True:
            rows = await repo.query(
                DELETE_ORPHAN_DIRECTORIES_CYPHER,
                pid=project_id,
                dir_paths=list(existing_dir_paths),
                batch_size=_BATCH_SIZE,
            )
            if not rows:
                break
            _accumulate_rows(stats, rows)
            if len(rows) < _BATCH_SIZE:
                break

    # --- Pass 3: orphan packages (iterate to fixpoint) -------------------
    while True:
        rows = await repo.query(
            DELETE_ORPHAN_PACKAGES_CYPHER,
            pid=project_id,
            batch_size=_BATCH_SIZE,
        )
        if not rows:
            break
        _accumulate_rows(stats, rows)

    # --- Pass 4: orphan arch groups (iterate to fixpoint) ----------------
    while True:
        rows = await repo.query(
            DELETE_ORPHAN_ARCH_GROUPS_CYPHER,
            pid=project_id,
            batch_size=_BATCH_SIZE,
        )
        if not rows:
            break
        _accumulate_rows(stats, rows)

    logger.info(
        "purge_orphaned_nodes: project=%s, total=%d "
        "(files=%d, modules=%d, classes=%d, functions=%d, "
        "smells=%d, packages=%d, arch_groups=%d, directories=%d)",
        project_id, stats.total(),
        stats.files_deleted, stats.modules_deleted,
        stats.classes_deleted, stats.functions_deleted,
        stats.smells_deleted, stats.packages_deleted,
        stats.arch_groups_deleted, stats.directories_deleted,
    )
    return stats


def _accumulate_rows(stats: PurgeOrphansStats, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        fqn = row.get("fqn") or ""
        label = row.get("label") or ""
        if not fqn:
            continue
        stats.deleted_fqns.append(fqn)
        stats.deleted_labels.append(label)
        if label == _FILE_LABEL:
            stats.files_deleted += 1
        elif label in _MODULE_LABELS:
            stats.modules_deleted += 1
        elif label == _CLASS_LABEL:
            stats.classes_deleted += 1
        elif label == _FUNCTION_LABEL:
            stats.functions_deleted += 1
        elif label in _SMELL_LABELS:
            stats.smells_deleted += 1
        elif label in _PACKAGE_LABELS:
            stats.packages_deleted += 1
        elif label == _ARCH_GROUP_LABEL:
            stats.arch_groups_deleted += 1
        elif label == _DIRECTORY_LABEL:
            stats.directories_deleted += 1
