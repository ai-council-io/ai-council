"""Central registry of language-specific grouping labels + marker labels.

Every language adds its own package/module/file labels (PythonPackage,
PHPNamespace, TSPackage, CSharpNamespace, CppNamespace, CFile, …).  Enumerating
them in every Cypher filter / config dict is a maintenance hazard, so at write
time each grouping node also gets a shared marker label:

  * ``:CodePackage`` — package/namespace-level grouping nodes.
  * ``:CodeModule``  — module/file-level nodes (the unit that DEFINES code).

Domain queries filter on the markers (``WHERE n:CodePackage``) instead of
enumerating concrete labels, so adding a language only means registering its
labels here.  Lives in ``shared`` so graph-service, analysis-worker and any
other service use one source of truth.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ai_council_shared.overlays import OVERLAY_MARK

if TYPE_CHECKING:
    from collections.abc import Iterable

# The marker EVERY node carries, governed ones included. `upsert_node` / `batch_upsert` write it
# (`SET n:Entity…`), the domain writers that create nodes of their own add it (`SET c:Entity` on
# conventions, claims and review requests), and graph-service's
# startup migration puts it on anything that slipped past. So a scan over `:Entity` is a scan
# over every node — and the Query RPC's plan guard has to read it as one. Measured 2026-09-14 on
# the dev graph, every label the governed nodes carry:
#
#     MATCH (n) WHERE n:KnowledgeEntry OR n:Convention
#     UNWIND labels(n) AS l RETURN l, count(*)
#         Entity 4600 · KnowledgeEntry 4138 · Convention 462
ENTITY_MARKER = "Entity"

# The marker a node of a project's BASE graph carries beside `:Entity`; a branch or task overlay
# copy (`<pid>::overlay/…`) never does. It exists for one index, `idx_fqn_text_base`: the shared
# `idx_fqn_text_entity` holds every overlay copy too, and measured 2026-09-29 on the stand 2.95 of
# 3.51 million entities were overlays, so a knowledge pattern count's `CONTAINS 'mcp'` walked
# 217 157 index entries to find 3 487 base ones. The count is scoped to a base project_id, so the
# overlays were never its answer — only its cost.
#
# Set by `base_entity_mark` in the same statement that makes a node an `:Entity`, so the overlay
# rule has one spelling; graph-service's startup migration marks what was written before.
BASE_ENTITY_MARKER = "BaseEntity"


def base_entity_mark(var: str) -> str:
    """Cypher that marks node ``var`` as a base-graph entity unless it lives in an overlay.

    Decided from the node's own ``project_id`` at write time, so a writer needs no parameter and
    cannot disagree with `ai_council_shared.overlays.is_overlay_project_id`: both read
    ``OVERLAY_MARK``. A node with no ``project_id`` belongs to no project's base and is left alone.

    What it does not do: take the mark OFF. A node's ``project_id`` does not move between a base
    and an overlay, so nothing needs to.
    """
    if not re.fullmatch(r"[A-Za-z_]\w*", var):
        raise ValueError(f"not a Cypher variable: {var!r}")
    return (
        f"FOREACH (_ IN CASE WHEN {var}.project_id IS NULL "
        f"OR {var}.project_id CONTAINS '{OVERLAY_MARK}' THEN [] ELSE [1] END | "
        f"SET {var}:{BASE_ENTITY_MARKER}) "
    )


# The markers that say nothing about what a node IS, because nodes of every type carry them:
# every node `ENTITY_MARKER`, every node of a project's base graph `BASE_ENTITY_MARKER` —
# governed ones included. Measured 2026-09-30 on the stand:
#
#     MATCH (k:KnowledgeEntry) RETURN k:BaseEntity, count(*)   ->  TRUE 5685
#     MATCH (c:Convention)     RETURN c:BaseEntity, count(*)   ->  TRUE 1781
#
# Two readers need exactly this set. A node's type is never one of them, not even as the fallback
# for a node that carries only markers (`node_type_expr`, `specific_label`). And a scan of any of
# them walks every node, which the Query RPC's plan guard must judge as such — ADR-185 added the
# second one, and until it was listed here the guard let `MATCH (n:BaseEntity)` reach every
# knowledge entry and convention, and `node_type_expr` read 4 808 external findings as the type
# `BaseEntity`.
UNIVERSAL_MARKERS: tuple[str, ...] = (ENTITY_MARKER, BASE_ENTITY_MARKER)

CODE_PACKAGE_MARKER = "CodePackage"
CODE_MODULE_MARKER = "CodeModule"
# Finding marker — native finding nodes (smells) also get ``:Finding`` so a single
# cross-source query ``MATCH (f:Finding)`` sees native smells AND external findings
# (source-first, ADR-040). External findings carry the ``Finding`` label directly.
FINDING_MARKER = "Finding"

# Package/namespace-level grouping labels (one or more per language).
PACKAGE_LABELS: frozenset[str] = frozenset({
    "PythonPackage",
    "PHPNamespace",
    "TSPackage",
    "CSharpNamespace",
    "CppNamespace",
    "JavaPackage",
    "KotlinPackage",
    "RustModule",
})

# Module/file-level labels (the logical unit that DEFINES classes/functions).
MODULE_LABELS: frozenset[str] = frozenset({
    "PythonModule",
    "TSModule",
    "PHPFile",
    "CSharpFile",
    "CppFile",
    "CFile",
    "JavaFile",
    "KotlinFile",
    "RustFile",
})

# Native finding labels that also get the ``:Finding`` marker (ADR-040).
FINDING_LABELS: frozenset[str] = frozenset({"ArchSmell", "CodeSmell"})

# Labels allowed to act as a PARENT in the physical code tree (the Code
# Browser).  That tree is filesystem containment (Directory→Directory/File)
# plus what a file defines (File→Class/Function, Class→Function) — nothing
# else.
#
# It used to be defined negatively ("any parent that is not :CodePackage or
# :CodeModule"), and every logical layer added afterwards leaked into it: the
# DDD layer put ``BoundedContext``-CONTAINS→``PythonPackage`` in the tree, so
# the browser grew roots named ``ai-council-3`` whose children were raw dotted
# package FQNs, and the data layer added ``DataSource``-CONTAINS→``Table``.  A
# blocklist has to be extended by whoever adds the next layer; an allowlist
# keeps the code tree physical by construction.  Logical layers keep their own
# surfaces (architecture overview, dependencies, data views).
FILE_TREE_PARENT_LABELS: frozenset[str] = frozenset({
    "Directory",
    "File",
    "Class",
    "Function",
})

# Concrete grouping labels that still need per-label fqn indexes / cleanup.
ALL_GROUPING_LABELS: tuple[str, ...] = tuple(sorted(PACKAGE_LABELS | MODULE_LABELS))

# Marker labels — every label a writer adds beside a node's own type, all excluded when a node's
# SPECIFIC label is read (`node_type_expr`, `specific_label`). Complete by derivation, not by
# memory: `tests/unit/test_architecture/test_every_label_a_writer_adds_is_a_marker.py` reads every
# `SET <var>:<Label>` the product spells and fails on a label that is not here.
MARKER_LABELS: tuple[str, ...] = (
    *UNIVERSAL_MARKERS, CODE_PACKAGE_MARKER, CODE_MODULE_MARKER, FINDING_MARKER,
)


def marker_for(label: str) -> str | None:
    """Return the marker label for a grouping/finding label, or None."""
    if label in PACKAGE_LABELS:
        return CODE_PACKAGE_MARKER
    if label in MODULE_LABELS:
        return CODE_MODULE_MARKER
    if label in FINDING_LABELS:
        return FINDING_MARKER
    return None


# Labels whose READS carry a rule that the row itself cannot express (ADR-078).
#
# A `:KnowledgeEntry` or a `:Convention` is not simply "there". Whether a reader
# may see one depends on a predicate that lives in graph-service and nowhere
# else: the draft filter (`is_draft`/`draft_owner_id` against the asking user),
# the provisional expiry (`provisional_until` against now), the soft-delete and
# archive stamps, and — for knowledge — which branches the reader can reach.
# None of that is derivable from a returned row, so a query that does not carry
# the predicate does not get a smaller answer, it gets a WRONG one.
#
# This is the most repeated defect in the programme's history, and every
# occurrence was a query written outside the service that owns the graph:
#
#   * the canonical export ran its own Cypher with no `$uid` at all, so a
#     bundle carried every user's private drafts with the owner's email
#     (AF-123 — see `domain/drafts.py`);
#   * `brief_me_on` ran its own copy through the generic `Query` RPC and saw
#     neither branch scope nor the draft filter, so another user's drafts
#     appeared in the brief (2026-08-02 — see `KNOWLEDGE_FOR_BRIEFING_CYPHER`);
#   * the ticket detail read folded in `(:KnowledgeEntry)-[:DISTILLED_FROM]->`
#     with no predicate at all, so a deleted, archived, provisional or foreign
#     draft note rendered on the ticket screen (AF-155).
#
# So the rule stops being "remember the predicate" and becomes "these labels are
# read through the domain": a static gate refuses such Cypher outside
# graph-service, and the `Query` RPC refuses it at runtime.
#
# DERIVED, not maintained by hand. `test_governed_labels_derived.py` reads
# graph-service's own guard predicates — the aliases that carry `is_draft`,
# `provisional_until`, `deleted_at`, `archived_at`, `closed_at` or `tombstone`, resolved to
# the label they are bound to — and fails when a label acquires a guard without
# joining this set. The author of the next predicate does not have to know this
# file exists.
GOVERNED_LABELS: frozenset[str] = frozenset({
    "KnowledgeEntry",
    "Convention",
    # A claim's read predicate is its line and its archive (ADR-195): a raw read hands every
    # line's position, archived ones included, to a reader standing on one.
    "KnowledgeClaim",
    # A review request's is its status and `closed_at` (KC-2.3/2.4): a raw read counts answered,
    # obsolete and closed requests as work waiting, and every one names its line and its entry.
    "ClaimReviewRequest",
    # A revision's is its line and its `tombstone` (ADR-233): a raw read hands one line's text of an entry,
    # or its deletion there, to a reader on any line.
    "KnowledgeRevision",
})


_VARIABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def governed_exclusion(variable: str) -> str:
    """`NOT n:Convention AND NOT n:KnowledgeEntry` for ``variable`` — what a broad scan must say.

    What this does NOT do: make a query correct. It renders only the clause the Query RPC's plan
    guard reads; everything else in the WHERE is still the caller's.

    A query sent through the generic `Query` RPC that walks every node — an unlabelled pattern,
    or a scan of `:Entity`, which every node carries — is refused unless it states, for that
    variable, which governed labels it will not touch (graph-service `_refuse_by_plan`). Typed by
    hand, that clause names the governed set as it was on the day it was typed; rendered from
    `GOVERNED_LABELS`, a label that joins the set joins every such query with it.
    """
    if not _VARIABLE.match(variable):
        msg = f"not a Cypher variable name: {variable!r}"
        raise ValueError(msg)
    return " AND ".join(f"NOT {variable}:{label}" for label in sorted(GOVERNED_LABELS))


def project_scope_match(
    variable: str,
    label: str | None,
    *,
    project: str = "$pid",
    operator: str = "=",
    optional: bool = False,
) -> str:
    """A match of one project's nodes of ``label``, seeking the only index the scope has.

    Renders `MATCH (s:Entity) USING INDEX s:Entity(project_id) WHERE s.project_id = $pid AND
    s:ArchSmell `, ending INSIDE the WHERE so a caller appends its own `AND …`. A caller that
    writes `WHERE` after it gets a syntax error on its first test rather than a silent scan.
    ``label=None`` matches every node of the project and ends after the project test, for a caller
    whose own `AND (…)` names several labels: written instead as `MATCH (n {project_id: $pid})
    WHERE n:File OR n:Class …`, the planner answers with one scan per label over every project of
    the store (the orphan purge, 63 s for one project on a 6.3 M-node store, 2026-10-23).

    Why not `MATCH (s:ArchSmell {project_id: $pid})`, which says the same thing: per-label
    indexes are created by the write path for ``fqn`` only (`Neo4jRepository._ensure_label_index`,
    the 2026-07-24 incident), so a label has no index on ``project_id`` and never will. The scope
    has exactly one, `idx_project_id_entity` on `:Entity(project_id)`, and every node carries the
    marker (ADR-117) — so the labelled form reads every node of that label in every project to
    find one project's. Measured on the dev stand 2026-10-16, 288 788 `:ArchSmell` install-wide:
    counting one project's took 2 543 ms cold and 398 ms warm through the label, 143 ms and 21 ms
    through the marker's index; narrowed to one file's path, 74 ms.

    The hint is pinned rather than left to the planner because the planner drifts as the data
    grows: ADR-137 measured a `CONTAINS` read that chose the index on one store and a scan on a
    bigger one. `dbms.cypher.hints_error` is false here, so a hint whose index is missing is a
    notification rather than a failure — the index is in the bootstrap set either way.

    What this does NOT do: make a read cheap. It removes the scan of other projects' nodes; what
    is left is the project's own rows, which a caller still has to bound (a limit, a path, a
    severity). And it is for a READ of a scope — a write that creates nodes names its own label.

    Held by `tests/unit/test_architecture/test_a_project_scoped_problem_read_seeks_its_project.py`
    for the labels where the scan is the cost; that gate names its own population.
    """
    if not _VARIABLE.match(variable):
        msg = f"not a Cypher variable name: {variable!r}"
        raise ValueError(msg)
    if label is not None and not _VARIABLE.match(label):
        msg = f"not a Cypher label: {label!r}"
        raise ValueError(msg)
    clause = "OPTIONAL MATCH" if optional else "MATCH"
    labelled = "" if label is None else f"AND {variable}:{label} "
    return (
        f"{clause} ({variable}:{ENTITY_MARKER}) "
        f"USING INDEX {variable}:{ENTITY_MARKER}(project_id) "
        f"WHERE {variable}.project_id {operator} {project} {labelled}"
    )


def repository_flag(alias: str) -> str:
    """Whether the `Directory` bound to ``alias`` is a repository's top level (ADR-046), as a predicate.

    The analysis writes `is_repository` as a boolean, and it reaches Neo4j through the graph
    proto's ``map<string, string>`` as the STRING ``"true"`` — measured 2026-10-23, 64 of 64 on the
    stand. Compared with the boolean `true`, as the orphan purge's partial-root guard did, it
    matched none, so the guard that keeps a walk from inside one repository from deleting every
    other repository's nodes never fired. Every stored spelling reads alike here; absent reads NULL,
    which no WHERE takes for a repository.
    """
    if not _VARIABLE.match(alias):
        msg = f"not a Cypher variable name: {alias!r}"
        raise ValueError(msg)
    return f"toLower(toString({alias}.is_repository)) = 'true'"


def node_type_expr(alias: str) -> str:
    """A Cypher expression for the SPECIFIC label of the node bound to ``alias``.

    What this does NOT do: order anything. It picks the first label that is not a marker, and a
    node carrying two specific labels gets whichever Neo4j lists first — the same as before, for a
    shape no writer here produces.

    Why it exists: every node carries `:Entity` (see ``ENTITY_MARKER``), and Neo4j does not order
    ``labels()``, so ``labels(n)[0]`` is a marker as often as not — measured 2026-09-21, 63 608 of
    63 608 knowledge-gap rows on the `ai_council` project read ``Entity``. The markers come from
    ``MARKER_LABELS`` rather than a list typed here, so a marker added to the registry is excluded
    from every type read at once. A node carrying only markers (an external finding is exactly
    ``[Entity, BaseEntity, Finding]``) falls back to its most specific marker instead of null
    (M11) — never to one of ``UNIVERSAL_MARKERS``, which say nothing about any node — and a
    top-level repository directory (``is_repository``, ADR-046) reads as ``Repository``. The
    boolean arrives as the STRING ``'true'`` through the graph proto's ``map<string, string>``,
    so both shapes are accepted. `specific_label` is the same reading for labels already in Python.
    """
    if not _VARIABLE.match(alias):
        msg = f"not a Cypher variable name: {alias!r}"
        raise ValueError(msg)
    specific = f"[l IN labels({alias}) WHERE NOT l IN {_cypher_list(MARKER_LABELS)}][0]"
    marker_fallback = f"[l IN labels({alias}) WHERE NOT l IN {_cypher_list(UNIVERSAL_MARKERS)}][0]"
    return (
        f"CASE WHEN {repository_flag(alias)} THEN 'Repository' "
        f"ELSE coalesce({specific}, {marker_fallback}) END"
    )


def specific_label(labels: Iterable[object]) -> str | None:
    """The SPECIFIC label among a node's ``labels`` — `node_type_expr` for a reader holding a list.

    What this does NOT do: see ``is_repository``. A list of labels does not carry the property, so
    a repository's top-level directory reads as ``Directory`` here and as ``Repository`` through
    `node_type_expr`; ask the graph with that expression when the difference matters.

    The first label outside ``MARKER_LABELS``; failing that the first marker that says something
    about the node (an external finding is ``Finding``); None for a node carrying nothing but
    ``UNIVERSAL_MARKERS``. Order of ``labels`` is whatever the store returned and is never trusted
    further than that: Neo4j lists labels by token id, so a marker created early reads first.
    """
    names = [str(label) for label in labels]
    for excluded in (MARKER_LABELS, UNIVERSAL_MARKERS):
        for label in names:
            if label not in excluded:
                return label
    return None


def _cypher_list(labels: tuple[str, ...]) -> str:
    return "[" + ", ".join(f"'{label}'" for label in labels) + "]"
