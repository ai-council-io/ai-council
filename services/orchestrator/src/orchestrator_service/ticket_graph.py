"""Build the ``:Ticket`` / ``:TicketSource`` graph projection from a ticket (ADR-056).

Pure, side-effect-free helpers that turn one normalised ticketing ``Ticket``
(the provider-neutral shape ticketing-service returns) into the ``NodeRow`` / ``EdgeRow``
rows of ``ai_council_shared.graph_batch``, the same way
``analysis_worker.external_findings`` turns a ``Finding`` into ``:Finding`` nodes.
The sync activity writes these through the ``BatchUpsert`` RPC (``graph_batch.upsert_rows``).

Graph model (``knowledge/note/1149a495468347efa78da9a106d06e8a``, ADR-056):

* ``:Ticket`` — the ticket projection. FQN ``{project_id}::ticket/{source_id}/{external_id}``.
* ``:TicketSource`` — the source instance. FQN ``{project_id}::ticket_source/{source_id}``.
* ``(Ticket)-[:REPORTED_BY]->(TicketSource)`` — every ticket points at its source.
* ``(Ticket)-[:RELATES_TO {kind}]->(Ticket)`` — provider relations / parent-child.

``source_id`` here is the provider KIND ("redmine"), mirroring ``:AnalysisSource``
(NOT the ``project_ticket_source.id`` binding UUID, which is state-service's key).

Deliberately NOT built here: ``:MENTIONS`` (ticket→code) and
``(KnowledgeEntry)-[:DISTILLED_FROM]->(Ticket)``. Both follow from distillation
(phase 4/phase 5) rather than from the pull, and both are written by the reconcile step of the
sync activity — ``DISTILLED_FROM`` by :func:`build_distilled_from_edge` here, and
``MENTIONS`` by graph-service's ``ReconcileTicketMentions``, which derives it from the
distilled note's own resolved links (AF-69).

These nodes DO carry the ``:Entity`` marker — ``upsert_node`` sets it on everything it
writes, tickets included. The previous version of this paragraph claimed the opposite,
and readers acted on it: the derivation of ``MENTIONS`` has to exclude ``:Ticket``
targets explicitly, because a pattern naming a ticket FQN can otherwise produce a
``DOCUMENTS`` edge onto a ticket and make one ticket "mention" another as if it were
code. Conventions and knowledge bind by ``:Entity`` and therefore CAN attach here —
which is a fact to guard against, not one to assume away.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import TicketRecord
from ai_council_proto.ai_council.ticketing.v1 import Ticket
from ai_council_shared.graph_batch import EdgeRow, NodeRow

#: Distillation status stamped on a freshly-projected ticket. phase 3b writes the
#: graph projection but does NOT distill (no LLM / agent-job-worker), so the
#: ticket stays ``pending`` until phase 4 runs the agent and flips it to ``distilled``.
PENDING_DISTILL_STATE = "pending"


def ticket_source_fqn(project_id: str, source_id: str) -> str:
    """Stable FQN (MERGE key) of the ``:TicketSource`` node."""
    return f"{project_id}::ticket_source/{source_id}"


def ticket_fqn(project_id: str, source_id: str, external_id: str) -> str:
    """Stable FQN (MERGE key) of a ``:Ticket`` node — the role FQN plays (ADR-056)."""
    return f"{project_id}::ticket/{source_id}/{external_id}"


def _ts_to_iso(ts: Timestamp | None) -> str:
    """Render a proto ``Timestamp`` as an ISO-8601 UTC string; "" when unset."""
    if ts is None or ts.seconds == 0:
        return ""
    return datetime.fromtimestamp(ts.seconds, tz=UTC).isoformat()


def _journals_json(ticket: Ticket) -> str:
    """Compact JSON array of the ticket's journals for the ``:Ticket`` node.

    Neo4j node properties are ``map<string, string>``, so the change history is
    serialised to a single JSON string; the api-gateway detail read parses it
    back into an array. ``ensure_ascii=False`` keeps Cyrillic readable on disk.
    """
    return json.dumps(
        [
            {
                "author": j.author,
                "notes": j.notes,
                "changes": list(j.changes),
                "created_on": _ts_to_iso(j.created_on),
            }
            for j in ticket.journals
        ],
        ensure_ascii=False,
    )


def _attachments_json(ticket: Ticket) -> str:
    """Compact JSON array of the ticket's attachments for the ``:Ticket`` node
    (same node-property rationale as :func:`_journals_json`)."""
    return json.dumps(
        [
            {
                "filename": a.filename,
                "filesize": a.filesize,
                "content_url": a.content_url,
                "description": a.description,
                "author": a.author,
                "created_on": _ts_to_iso(a.created_on),
            }
            for a in ticket.attachments
        ],
        ensure_ascii=False,
    )


def _node(
    fqn: str,
    label: str,
    project_id: str,
    props: dict[str, object],
    *,
    existing_only: bool = False,
) -> NodeRow:
    """Assemble one node row, stringifying + dropping empty properties.

    Graph properties are ``map<string, string>``: every value is coerced to a
    string and empties are dropped, so an absent optional field simply has no
    property rather than a ``""`` one. ``project_id`` is set both top-level and as
    a property, matching ``analysis_worker.storage.node_row``.

    A boolean is written in the graph's own spelling, ``"true"`` / ``"false"`` —
    the one ``analysis_worker.serialization`` writes and graph-service's readers
    compare against. ``str(False)`` is ``"False"``: a non-empty string, which every
    reader that asks "is it set?" by truthiness reads as yes. Until 2026-09-28 that
    put ``closed="true"`` on every open ticket the distillation agent read.
    """
    clean: dict[str, str] = {"project_id": project_id}
    for key, value in props.items():
        if value is None:
            continue
        text = json.dumps(value) if isinstance(value, bool) else str(value)
        if text == "":
            continue
        clean[key] = text
    return NodeRow(
        fqn=fqn, label=label, project_id=project_id, properties=clean,
        existing_only=existing_only,
    )


def build_ticket_source_node(
    project_id: str,
    source_id: str,
    provider: str,
    base_url: str,
    name: str,
) -> NodeRow:
    """Build the ``:TicketSource`` node for one bound source instance."""
    return _node(
        ticket_source_fqn(project_id, source_id),
        "TicketSource",
        project_id,
        {
            "source_id": source_id,
            "provider": provider,
            "name": name or provider,
            "base_url": base_url,
        },
    )


def build_ticket_distill_state_node(
    graph_fqn: str, distill_state: str, knowledge_fqn: str = "",
) -> NodeRow:
    """A STAMP on the ``:Ticket`` node: ONLY the distill state (+ knowledge FQN), and only if
    the node exists.

    What it does NOT do: create the ticket. It is an ``existing_only`` row, so graph-service
    sets these keys on the node the projection wrote and does nothing when there is none —
    the answer then counts one node fewer, which is how the writers below learn it. It used to
    be a MERGE of a partial node, and on 2026-10-01 the stand held 16 husks
    ``{project_id, distill_state, fqn, knowledge_fqn}`` for tickets whose projection had never
    landed; the Tickets page listed them first, as "(no subject)", badged "Distilled".

    The ``:Ticket`` node's ``distill_state`` is denormalised for the UI (which reads the graph,
    not Postgres), and the stamp sets it in place WITHOUT disturbing the ticket's other
    properties (subject/journals/attachments/…). Used both to write the state forward when a
    distill completes and to reconcile the graph with Postgres on every sweep. ``project_id``
    is derived from the FQN (``{project_id}::ticket/…``) so the caller need not thread it.
    """
    project_id = graph_fqn.split("::", 1)[0]
    return _node(
        graph_fqn,
        "Ticket",
        project_id,
        {"distill_state": distill_state, "knowledge_fqn": knowledge_fqn},
        existing_only=True,
    )


def build_distilled_from_edge(
    knowledge_fqn: str, ticket_graph_fqn: str,
) -> EdgeRow:
    """Edge ``(KnowledgeEntry)-[:DISTILLED_FROM]->(Ticket)`` — the distilled note
    points back at the ticket it was distilled from (ADR-056 §5, follow-up #10).

    Both endpoints already exist and carry the ``:Entity`` marker (the ticket node
    from the sync, the knowledge node from the distill agent's ``store_knowledge``),
    so the edge builder's ``MATCH (a:Entity {fqn})`` links them without recreating
    either.
    """
    return EdgeRow(
        source_fqn=knowledge_fqn, target_fqn=ticket_graph_fqn, edge_type="DISTILLED_FROM",
    )


def retain_distillation(
    nodes: list[NodeRow], edges: list[EdgeRow], record: TicketRecord,
) -> None:
    """Keep the original outcome on the full projection of an unchanged body.

    The daily reconcile may never see this record again. A missing node needs the
    same projection and provenance edge as an existing one.
    """
    for index, node in enumerate(nodes):
        if node.label != "Ticket":
            continue
        props = {**node.properties, "distill_state": record.distill_status}
        if record.knowledge_fqn:
            props["knowledge_fqn"] = record.knowledge_fqn
            edges.append(build_distilled_from_edge(record.knowledge_fqn, node.fqn))
        nodes[index] = replace(node, properties=props)


def build_ticket_graph(
    project_id: str,
    source_id: str,
    provider: str,
    base_url: str,
    ticket: Ticket,
) -> tuple[list[NodeRow], list[EdgeRow]]:
    """Build the ``:Ticket`` + ``:TicketSource`` nodes and edges for one ticket.

    ``source_id`` is the provider kind ("redmine"). Returns ``(nodes, edges)``
    ready for ``graph_batch.upsert_rows``. Idempotent by construction: every node's
    FQN is deterministic, so a re-pull upserts in place rather than duplicating.
    """
    t_fqn = ticket_fqn(project_id, source_id, ticket.external_id)
    src_fqn = ticket_source_fqn(project_id, source_id)

    nodes: list[NodeRow] = [
        build_ticket_source_node(
            project_id, source_id, provider, base_url, name=provider,
        ),
        _node(
            t_fqn,
            "Ticket",
            project_id,
            {
                "source_id": source_id,
                "external_id": ticket.external_id,
                "tracker": ticket.tracker,
                "subject": ticket.subject,
                "description": ticket.description,
                "status": ticket.status,
                "priority": ticket.priority,
                "assignee": ticket.assignee,
                "author": ticket.author,
                "url": ticket.web_url,
                "created_on": _ts_to_iso(ticket.created_on),
                "updated_on": _ts_to_iso(ticket.updated_on),
                # Display metadata (NOT in content_hash) — scalars as string
                # props (``_node`` coerces + drops empties), journals /
                # attachments as JSON strings (Neo4j props are string-valued).
                "category": ticket.category,
                "done_ratio": ticket.done_ratio,
                # How the TRACKER classifies the status, beside how it reads. Without
                # these two, every reader of this node — the UI, the distillation
                # prompt, `get_ticket` — had only a display name chosen by whoever
                # configured the tracker, and had to guess what it meant.
                "status_id": ticket.status_id,
                "status_is_closed": ticket.status_is_closed,
                "estimated_hours": ticket.estimated_hours,
                "spent_hours": ticket.spent_hours,
                "start_date": ticket.start_date,
                "due_date": ticket.due_date,
                "journals": _journals_json(ticket),
                "attachments": _attachments_json(ticket),
                "content_hash": ticket.fingerprint,
                "distill_state": PENDING_DISTILL_STATE,
            },
        ),
    ]

    edges: list[EdgeRow] = [
        EdgeRow(source_fqn=t_fqn, target_fqn=src_fqn, edge_type="REPORTED_BY"),
    ]
    for relation in ticket.relations:
        if not relation.target_external_id:
            continue
        edges.append(
            EdgeRow(
                source_fqn=t_fqn,
                target_fqn=ticket_fqn(project_id, source_id, relation.target_external_id),
                edge_type="RELATES_TO",
                properties={"kind": relation.kind} if relation.kind else {},
            ),
        )
    return nodes, edges
