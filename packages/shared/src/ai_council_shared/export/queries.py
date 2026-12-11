"""Client for the export subgraph RPC, and the raw snapshot it decodes into.

Three callers take a snapshot of a project's conventions and knowledge — the
orchestrator's APOC-on-mutation backup, the synchronous user export, and the
cross-project copy — and they all need the same record shape, the one
``build_export_envelope`` consumes. That shape, and the decode into it, live
here.

What is NOT here any more is the Cypher (AF-124). Until 2026-08-19 this module
held the export projection itself and ran it through graph-service's generic
``Query`` RPC, which put the knowledge graph's schema in a package that cannot
ask the graph anything. Two costs followed. Values came back JSON-encoded inside
strings, so every optional property needed a COALESCE to avoid arriving as the
literal ``"null"``. And the export could only judge a branch by what the row
happened to carry, which held right up until a rule needed the branch graph
itself. The projection now lives in ``graph_service.domain.export_subgraph``,
built from the same field registry, and this module calls ``ExportSubgraph`` like
any other client.

The field registry (``ai_council_shared.export.fields``) stays here in shared: it
is the FORMAT contract, read by the renderer, the parser and the domain alike.
The Cypher was never the contract — it was one implementation of it.

``SubgraphExportResult``'s field annotations are POSTPONED, like every other module
here, and what makes that safe is named rather than assumed (audit AF-251). Until the
AF-202 fix this module deliberately omitted ``from __future__ import annotations``: its
annotations were eagerly bound to the real ``RawConvention`` / ``RawKnowledgeEntry``
classes at import time, and that eager binding was the only reason Temporal's workflow
sandbox could resolve them. Resolve them it must — the decode runs ``get_type_hints(cls)``
inside the sandbox, and a name it cannot find is a workflow TASK failure that no
``try/except`` catches and Temporal retries about once a minute forever.

What replaced the accident is a fact: ``apoc_export_debouncer`` now imports
``.envelope`` and ``.queries`` BY THEIR DEFINING MODULES inside
``workflow.unsafe.imports_passed_through()``, so the sandbox holds the namespaces the
forward references need. The omission was a second, invisible guard on the same
property — invisible being the problem, since nothing said what would break if a later
reader "tidied" the missing line back in. Tested in ``test_apoc_export_debouncer``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from ai_council_proto.ai_council.graph.v1 import (
    ExportSubgraphRequest,
    GraphServiceStub,
)

from ai_council_shared.export.envelope import (
    BranchAnchor,
    RawConvention,
    RawKnowledgeEntry,
    RawKnowledgeRevision,
)
from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    REVISION_FIELDS,
    NodeField,
    carried_properties,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SubgraphExportResult:
    """Pair of raw node snapshots for downstream envelope building.

    ``withheld`` counts rows the DOMAIN declined to hand over, per reason —
    today only other people's drafts (AF-123). It rides along with the rows
    because a caller printing "67 conventions" while eight were held back is
    exactly how an export starts being trusted for something it did not do; the
    export policy's own drops are counted the same way and merge into one map.
    """

    conventions: list[RawConvention]
    knowledge_entries: list[RawKnowledgeEntry]
    withheld: dict[str, int] = field(default_factory=dict)


async def fetch_export_subgraph(
    project_id: str,
    graph_stub: GraphServiceStub,
    caller_user_id: str = "",
    *,
    all_drafts: bool = False,
) -> SubgraphExportResult:
    """Snapshot all conventions/knowledge for ``project_id`` from graph-service.

    Takes the stub the caller has already opened (via the shared ``create_stub``
    helper) and returns the raw thin-typed views that ``build_export_envelope``
    consumes. Callers own the channel lifecycle (open before, close after) and
    decide retry vs. error-out semantics, so failures propagate: a partial
    snapshot would silently corrupt the bundle.

    ``caller_user_id`` is not an authorisation check — that happened at the
    gateway — it is the identity the draft rule needs, because a draft belongs to
    its author. ``all_drafts`` overrides it for the backup path, where omitting
    rows would make the backup useless, and for an admin-declared whole-project
    migration.
    """
    resp = await graph_stub.export_subgraph(
        ExportSubgraphRequest(
            project_id=project_id,
            caller_user_id=caller_user_id,
            all_drafts=all_drafts,
        ),
    )
    payload = json.loads(resp.json_payload or "{}")

    conventions = [
        _record_to_convention(row) for row in payload.get("conventions", [])
    ]
    knowledge_entries = [
        _record_to_knowledge(row) for row in payload.get("knowledge_entries", [])
    ]
    withheld = {
        str(reason): int(count)
        for reason, count in (payload.get("withheld") or {}).items()
    }

    logger.info(
        "Exported subgraph for %s: %d conventions, %d knowledge entries, "
        "%d withheld",
        project_id, len(conventions), len(knowledge_entries), sum(withheld.values()),
    )
    return SubgraphExportResult(
        conventions=conventions,
        knowledge_entries=knowledge_entries,
        withheld=withheld,
    )


def _properties_from_row(
    row: dict, fields: tuple[NodeField, ...],
) -> dict:
    """Pull every carried property out of a record, by the registry.

    Same reason the projection is built from the registry: a field the registry
    declares cannot be forgotten on the way back in. Attribute names on the
    ``Raw*`` dataclasses equal the property names, so there is nothing to map.
    """
    return {
        field_.prop: str(row.get(field_.prop) or field_.default)
        for field_ in carried_properties(fields)
    }


def _record_to_convention(row: dict) -> RawConvention:
    return RawConvention(
        **_properties_from_row(row, CONVENTION_FIELDS),
        bindings=_fqn_list(row.get("bindings")),
    )


def _record_to_knowledge(row: dict) -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        **_properties_from_row(row, KNOWLEDGE_FIELDS),
        documents=_fqn_list(row.get("documents")),
        branches=_branch_anchors(row.get("branches")),
        revisions=_revisions(row.get("revisions")),
    )


def _revisions(value: object) -> list[RawKnowledgeRevision]:
    """Decode an entry's ``revisions`` list (ADR-233, BR-D4), by number.

    Degrades like the anchors: a value that is not a list, or an item that is not a map, is logged and left out.
    """
    if not isinstance(value, list):
        if value not in (None, ""):
            logger.warning("Expected revision list, got %r", value)
        return []
    revisions: list[RawKnowledgeRevision] = []
    for item in value:
        if not isinstance(item, dict):
            logger.warning("Skipping non-object revision: %r", item)
            continue
        revisions.append(
            RawKnowledgeRevision(
                **_properties_from_row(item, REVISION_FIELDS),
                branches=_branch_anchors(item.get("branches")),
            ),
        )
    return sorted(revisions, key=lambda r: (len(r.revision), r.revision))


def _branch_anchors(value: object) -> list:
    """Decode the ``branches`` list into typed anchors.

    Degrades to "no anchors" with a warning rather than raising: an entry whose
    branch data cannot be read is still an entry, and the export policy treats an
    unanchored entry conservatively anyway. Sorting is the domain's job now, but
    it is repeated here for the same reason the FQN lists are sorted — the
    snapshot has to be byte-deterministic whatever a future producer does.
    """
    if not isinstance(value, list):
        if value not in (None, ""):
            logger.warning("Expected branch anchor list, got %r", value)
        return []
    anchors = []
    for item in value:
        if not isinstance(item, dict):
            logger.warning("Skipping non-object branch anchor: %r", item)
            continue
        anchors.append(
            BranchAnchor(
                name=str(item.get("name", "")),
                repo_id=str(item.get("repo_id", "")),
                is_default=str(item.get("is_default", "")),
                status=str(item.get("status", "")),
                incarnation=str(item.get("incarnation", "1")),
                commit_sha=str(item.get("commit_sha", "")),
                anchor_state=str(item.get("anchor_state", "")),
                task_id=str(item.get("task_id", "")),
            ),
        )
    return sorted(anchors, key=lambda a: (a.name, a.repo_id))


def _fqn_list(value: object) -> list:
    """A sorted list of FQNs from an edge projection.

    Sorted here as well as in the domain and again in the envelope builder: the
    cost is nothing on the sizes involved, and the bundle's byte determinism is
    an invariant of the format rather than of any one producer.
    """
    if not isinstance(value, list):
        if value not in (None, ""):
            logger.warning("Expected FQN list, got %r", value)
        return []
    return sorted(str(item) for item in value)


__all__ = [
    "SubgraphExportResult",
    "fetch_export_subgraph",
]
