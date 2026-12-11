"""The project's convention + knowledge subgraph, as an export bundle needs it.

This is the read half of the portability seam; ``import_state`` and the two
Import RPCs are the write half. It answers one question — "everything this
project knows, with the standing of every entry" — and it lives here, in the
service that owns the graph, for two reasons that were each paid for once.

**The Cypher belongs to the domain (AF-124).** It used to live in
``packages/shared`` and run through the generic ``Query`` RPC, which meant the
knowledge graph's schema was written down in a package that cannot ask the graph
anything. Every consequence of that was small until it was not: values arrived
JSON-encoded in strings, so a Neo4j ``NULL`` had to be COALESCEd away lest it
become the literal ``"null"``; and the export's branch rule could only judge what
a row happened to carry, so the next rule needing a branch traversal would have
had nowhere to go. ADR-071 had already set the precedent in the other direction
(two RPCs instead of raw Cypher through ``Query``); this follows it.

**A read is a read (AF-123).** Because the export was not a domain read, it never
applied the rule every domain read applies: a draft belongs to its author. A
bundle therefore carried every user's private drafts, complete with the owner's
email, to whoever could click Export. The predicate is not re-implemented here —
it is the same ``draft_visibility_filter`` the knowledge and convention queries
use, and this module simply stopped being the exception.

**What travels is the registry's decision, not this file's.** The projection is
BUILT from ``ai_council_shared.export.fields``, so a property added there appears
here without anyone remembering to add it. That registry is the format contract
and stays in ``shared``, where the bundle renderer and the parser also read it.

**Nothing is dropped silently.** A row the draft rule hides is counted and the
count is returned, because a filter that reports "67 conventions" while having
withheld eight is how an export starts being trusted for something it did not do.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    REVISION_FIELDS,
    Kind,
    NodeField,
    carried_properties,
)

from graph_service.domain.drafts import draft_visibility_filter

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: Reason code for rows the draft rule withheld. Stable string: it reaches the
#: export response, the `X-AI-Council-Withheld` header and the operator's screen,
#: beside the three reasons the export policy already reports.
WITHHELD_FOREIGN_DRAFT = "draft_of_another_user"


def _projection(fields: tuple[NodeField, ...], alias: str) -> str:
    """Build the RETURN list of an export projection from the field registry.

    Every optional property is COALESCEd to its declared default so an unset
    property reads as the empty string rather than as a null the bundle would
    have to interpret. The identity is projected bare — a node without an FQN is
    not a node this export can describe, and hiding that behind a default would
    produce a bundle entry nothing can be keyed on.

    Built rather than written out so a field added to the registry cannot be
    missing here — the first of the ten hops this seam used to maintain by hand
    (AF-28).
    """
    parts: list[str] = []
    for field in carried_properties(fields):
        if field.kind is Kind.IDENTITY:
            parts.append(f"{alias}.{field.prop} AS {field.prop}")
        else:
            parts.append(
                f"COALESCE({alias}.{field.prop}, '{field.default}') AS {field.prop}",
            )
    return ", ".join(parts)


def _conventions_cypher(*, all_drafts: bool) -> str:
    """The convention half. ``all_drafts`` drops the visibility predicate."""
    where = "" if all_drafts else f"WHERE {draft_visibility_filter('c')} "
    return (
        "// export:conventions\n"
        "MATCH (c:Convention {project_id: $pid}) "
        f"{where}"
        "OPTIONAL MATCH (c)-[:APPLIES_TO]->(n) "
        # The `WHERE x IS NOT NULL` wrap means a convention with no bindings
        # returns [] rather than [null].
        "WITH c, [x IN collect(n.fqn) WHERE x IS NOT NULL] AS bindings "
        "RETURN "
        f"{_projection(CONVENTION_FIELDS, 'c')}, "
        "bindings "
        "ORDER BY c.fqn"
    )


# `branches` is a pattern comprehension rather than a second OPTIONAL MATCH:
# collecting a second edge kind after the first aggregation would multiply the
# rows. Each anchor carries the branch's identity AND the properties the export
# policy reads, so the caller can decide what may leave the project without a
# second round trip.
#
# `a.incarnation` — not `b.incarnation` — is the one that matters. A deleted
# branch whose name is later reused is a different line of work, and the
# admissible-anchor predicate compares the two; carrying the anchor's own value
# is what keeps a restored anchor invisible on a reused name (D7).
def _anchors_of(text: str) -> str:
    """The anchors of the text bound to ``text`` (an entry or a revision), as a list of maps."""
    return (
        f"[({text})-[a:ANCHORED_IN]->(b:Branch) | {{"
        "name: COALESCE(b.name, ''), "
        "repo_id: COALESCE(b.repo_id, ''), "
        "is_default: COALESCE(b.is_default, ''), "
        "status: COALESCE(b.status, ''), "
        "incarnation: COALESCE(a.incarnation, '1'), "
        "commit_sha: COALESCE(a.commit_sha, ''), "
        "anchor_state: COALESCE(a.anchor_state, ''), "
        "task_id: COALESCE(a.task_id, '')"
        "}]"
    )


_BRANCH_ANCHOR_PROJECTION = f"{_anchors_of('k')} AS branches"

#: The entry's revisions (ADR-233, BR-D4), each a map of the registry's carried properties and its own anchors
#: — every one, whatever line it stands on: like the entry's anchors this module CARRIES lines rather than
#: filtering by them, and the export policy decides what may leave. A pattern comprehension for the same reason
#: as the anchors: a second aggregation would multiply the rows.
_REVISIONS_PROJECTION = (
    "[(r:KnowledgeRevision)-[:REVISION_OF]->(k) | {"
    + ", ".join(
        f"{f.prop}: r.{f.prop}" if f.kind is Kind.IDENTITY else f"{f.prop}: COALESCE(r.{f.prop}, '{f.default}')"
        for f in carried_properties(REVISION_FIELDS)
    )
    + f", branches: {_anchors_of('r')}"
    "}] AS revisions"
)


def _knowledge_cypher(*, all_drafts: bool) -> str:
    """The knowledge half. ``all_drafts`` drops the visibility predicate."""
    where = "" if all_drafts else f"WHERE {draft_visibility_filter('k')} "
    return (
        "// export:knowledge\n"
        "MATCH (k:KnowledgeEntry {project_id: $pid}) "
        f"{where}"
        "OPTIONAL MATCH (k)-[:DOCUMENTS]->(n) "
        "WITH k, [x IN collect(n.fqn) WHERE x IS NOT NULL] AS documents "
        "RETURN "
        f"{_projection(KNOWLEDGE_FIELDS, 'k')}, "
        "documents, "
        f"{_BRANCH_ANCHOR_PROJECTION}, "
        f"{_REVISIONS_PROJECTION} "
        "ORDER BY k.fqn"
    )


# Module-level constants, not calls inside the fetch: the property-declaration
# gate (`test_node_properties_are_declared.py`) reads this module's own string
# constants to learn which properties the domain reads, and a query assembled
# inside a function would be invisible to it.
EXPORT_CONVENTIONS_CYPHER = _conventions_cypher(all_drafts=False)
EXPORT_CONVENTIONS_ALL_DRAFTS_CYPHER = _conventions_cypher(all_drafts=True)
EXPORT_KNOWLEDGE_CYPHER = _knowledge_cypher(all_drafts=False)
EXPORT_KNOWLEDGE_ALL_DRAFTS_CYPHER = _knowledge_cypher(all_drafts=True)

#: Rows the visibility predicate hid, counted rather than guessed. Written as a
#: count instead of "rows fetched minus rows returned" because the filter runs in
#: Cypher: the hidden rows never cross the service boundary, which is the point.
COUNT_FOREIGN_DRAFTS_CYPHER = """
// export:withheld-drafts
MATCH (c:Convention {project_id: $pid})
WHERE c.is_draft = 'true' AND COALESCE(c.draft_owner_id, '') <> $uid
RETURN count(c) AS withheld
UNION ALL
MATCH (k:KnowledgeEntry {project_id: $pid})
WHERE k.is_draft = 'true' AND COALESCE(k.draft_owner_id, '') <> $uid
RETURN count(k) AS withheld
"""


def _rows_to_entries(
    rows: list[dict[str, Any]], fields: tuple[NodeField, ...], *edges: str,
) -> list[dict[str, Any]]:
    """Project each record down to the registry's properties plus its edges.

    Reading by the registry rather than passing the row through keeps the answer
    to "what does an export carry" in exactly one place, and stops a query that
    happens to return something extra from quietly widening the bundle.
    """
    entries: list[dict[str, Any]] = []
    for row in rows:
        entry: dict[str, Any] = {
            f.prop: str(row.get(f.prop) or "") for f in carried_properties(fields)
        }
        for edge in edges:
            value = row.get(edge) or []
            if edge == "branches":
                entry[edge] = _sorted_anchors(value)
            elif edge == "revisions":
                entry[edge] = _sorted_revisions(value)
            else:
                entry[edge] = sorted(str(v) for v in value)
        entries.append(entry)
    return entries


def _sorted_revisions(value: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """The revisions of one entry, by number, each with its carried properties and sorted anchors."""
    revisions = [
        {
            **{f.prop: str(item.get(f.prop) or "") for f in carried_properties(REVISION_FIELDS)},
            "branches": _sorted_anchors(item.get("branches") or []),
        }
        for item in value
        if isinstance(item, dict)
    ]
    return sorted(revisions, key=lambda r: (len(r["revision"]), r["revision"]))


def _sorted_anchors(value: Any) -> list[dict[str, str]]:  # noqa: ANN401
    """Branch anchors, ordered so the bundle's bytes are stable.

    Neo4j makes no ordering promise about a pattern comprehension, and the
    canonical format pins byte determinism — two exports of an unchanged project
    must produce the same bytes or every diff of a backup is noise.
    """
    anchors = [
        {str(k): str(v or "") for k, v in item.items()}
        for item in value
        if isinstance(item, dict)
    ]
    return sorted(anchors, key=lambda a: (a.get("name", ""), a.get("repo_id", "")))


async def fetch_subgraph(
    repo: Neo4jRepository,
    project_id: str,
    caller_user_id: str = "",
    *,
    all_drafts: bool = False,
) -> dict[str, Any]:
    """Everything this project knows, with the standing of every entry.

    ``all_drafts`` is the backup contract (ADR-023 layer 2 and the DR restore it
    feeds) and the admin-declared whole-project migration. Everyone else — the
    user export, the cross-project copy — sees their own drafts and nobody
    else's, and is told how many rows that hid.
    """
    conv_rows = await repo.query(
        EXPORT_CONVENTIONS_ALL_DRAFTS_CYPHER if all_drafts
        else EXPORT_CONVENTIONS_CYPHER,
        pid=project_id, uid=caller_user_id,
    )
    kn_rows = await repo.query(
        EXPORT_KNOWLEDGE_ALL_DRAFTS_CYPHER if all_drafts
        else EXPORT_KNOWLEDGE_CYPHER,
        pid=project_id, uid=caller_user_id,
    )

    withheld: dict[str, int] = {}
    if not all_drafts:
        hidden = sum(
            int(row.get("withheld") or 0)
            for row in await repo.query(
                COUNT_FOREIGN_DRAFTS_CYPHER, pid=project_id, uid=caller_user_id,
            )
        )
        if hidden:
            withheld[WITHHELD_FOREIGN_DRAFT] = hidden

    result = {
        "conventions": _rows_to_entries(conv_rows, CONVENTION_FIELDS, "bindings"),
        "knowledge_entries": _rows_to_entries(
            kn_rows, KNOWLEDGE_FIELDS, "documents", "branches", "revisions",
        ),
        "withheld": withheld,
    }
    logger.info(
        "exported subgraph for %s: %d conventions, %d knowledge entries, "
        "%d withheld (all_drafts=%s)",
        project_id, len(result["conventions"]), len(result["knowledge_entries"]),
        sum(withheld.values()), all_drafts,
    )
    return result


CLASSIFY_IMPORT_TARGETS_CYPHER = """
// export:classify-import-targets
UNWIND $pairs AS pair
OPTIONAL MATCH (n {fqn: pair.target_fqn, project_id: $pid})
WHERE n:Convention OR n:KnowledgeEntry
RETURN pair.source_fqn AS source_fqn,
       pair.target_fqn AS target_fqn,
       (n IS NOT NULL) AS occupied,
       COALESCE(n.imported_source_fqn, '') AS existing_source_fqn,
       COALESCE(n.content_hash, '') AS existing_content_hash,
       COALESCE(n.name, n.title, '') AS existing_label
"""


async def classify_import_targets(
    repo: Neo4jRepository,
    project_id: str,
    pairs: list[dict[str, str]],
) -> dict[str, Any]:
    """What each candidate FQN would land on in this project.

    Facts about the graph only — occupied or not, whose copy it is, what body it
    holds, what it is called. The VERDICT (conflict / identical / own copy /
    clean) stays with the caller, because that vocabulary belongs to the
    cross-project copy feature and the comparison it needs is against the body
    hash of the entry the user selected, which lives on the caller's side.

    ``existing_source_fqn`` is the linchpin: a node stamped with the same source
    FQN is a previous copy of this very entry, so a re-run of the copy is an
    update rather than a pile of renamed twins.
    """
    if not pairs:
        return {"targets": []}
    rows = await repo.query(
        CLASSIFY_IMPORT_TARGETS_CYPHER, pid=project_id, pairs=pairs,
    )
    return {
        "targets": [
            {
                "source_fqn": str(row.get("source_fqn") or ""),
                "target_fqn": str(row.get("target_fqn") or ""),
                "occupied": bool(row.get("occupied")),
                "existing_source_fqn": str(row.get("existing_source_fqn") or ""),
                "existing_content_hash": str(row.get("existing_content_hash") or ""),
                "existing_label": str(row.get("existing_label") or ""),
            }
            for row in rows
        ],
    }


__all__ = [
    "CLASSIFY_IMPORT_TARGETS_CYPHER",
    "COUNT_FOREIGN_DRAFTS_CYPHER",
    "EXPORT_CONVENTIONS_ALL_DRAFTS_CYPHER",
    "EXPORT_CONVENTIONS_CYPHER",
    "EXPORT_KNOWLEDGE_ALL_DRAFTS_CYPHER",
    "EXPORT_KNOWLEDGE_CYPHER",
    "WITHHELD_FOREIGN_DRAFT",
    "classify_import_targets",
    "fetch_subgraph",
]
