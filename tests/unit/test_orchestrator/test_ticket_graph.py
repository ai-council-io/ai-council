"""Unit tests for the ``:Ticket`` / ``:TicketSource`` graph projection (ADR-056).

Proves the pure builder emits the right node labels, FQNs, properties, and
REPORTED_BY / RELATES_TO edges from a normalised ticket — and that the projection
carries NO ``:Entity`` marker (these nodes are not code).
"""
from __future__ import annotations

import json

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.ticketing.v1 import (
    Ticket,
    TicketAttachment,
    TicketJournalEntry,
    TicketRelation,
)
from orchestrator_service.ticket_graph import (
    build_ticket_graph,
    ticket_fqn,
    ticket_source_fqn,
)

_PID = "proj-1"
_PROVIDER = "redmine"
_BASE_URL = "https://redmine.example.com"


def _ticket(**overrides: object) -> Ticket:
    base: dict[str, object] = {
        "external_id": "42",
        "tracker": "Bug",
        "subject": "Login fails",
        "description": "Steps to reproduce...",
        "status": "In Progress",
        "priority": "High",
        "assignee": "alice",
        "author": "bob",
        "web_url": "https://redmine.example.com/issues/42",
        "created_on": Timestamp(seconds=1_600_000_000),
        "updated_on": Timestamp(seconds=1_600_100_000),
        "fingerprint": "sha256:abcdef",
        "relations": [],
    }
    base.update(overrides)
    return Ticket(**base)  # type: ignore[arg-type]


def test_builds_ticket_and_source_nodes() -> None:
    nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, _ticket())

    by_label = {n.label: n for n in nodes}
    assert set(by_label) == {"Ticket", "TicketSource"}

    ticket_node = by_label["Ticket"]
    assert ticket_node.fqn == f"{_PID}::ticket/redmine/42"
    assert ticket_node.fqn == ticket_fqn(_PID, _PROVIDER, "42")
    assert ticket_node.project_id == _PID
    props = ticket_node.properties
    assert props["project_id"] == _PID
    assert props["source_id"] == "redmine"
    assert props["external_id"] == "42"
    assert props["tracker"] == "Bug"
    assert props["subject"] == "Login fails"
    assert props["status"] == "In Progress"
    assert props["priority"] == "High"
    assert props["url"] == "https://redmine.example.com/issues/42"
    assert props["content_hash"] == "sha256:abcdef"
    # phase 3b writes the projection but does not distill.
    assert props["distill_state"] == "pending"
    # Timestamps are rendered ISO-8601 UTC.
    assert props["created_on"].startswith("2020-09-13T")
    assert props["updated_on"].startswith("2020-09-14T")

    source_node = by_label["TicketSource"]
    assert source_node.fqn == ticket_source_fqn(_PID, _PROVIDER)
    assert source_node.properties["source_id"] == "redmine"
    assert source_node.properties["provider"] == "redmine"
    assert source_node.properties["base_url"] == _BASE_URL


def test_nodes_carry_no_entity_marker() -> None:
    # The projection must never label a ticket as an :Entity — knowledge and
    # conventions bind by :Entity and must not attach to tickets (ADR-056).
    nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, _ticket())
    assert all(n.label in {"Ticket", "TicketSource"} for n in nodes)
    assert all(n.label != "Entity" for n in nodes)


def test_reported_by_edge() -> None:
    _, edges = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, _ticket())
    reported = [e for e in edges if e.edge_type == "REPORTED_BY"]
    assert len(reported) == 1
    edge = reported[0]
    assert edge.source_fqn == ticket_fqn(_PID, _PROVIDER, "42")
    assert edge.target_fqn == ticket_source_fqn(_PID, _PROVIDER)


def test_relates_to_edges_from_relations() -> None:
    ticket = _ticket(
        relations=[
            TicketRelation(kind="blocks", target_external_id="99"),
            TicketRelation(kind="relates", target_external_id="7"),
            # A relation with no target is dropped (nothing to point at).
            TicketRelation(kind="parent", target_external_id=""),
        ],
    )
    _, edges = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, ticket)
    relates = [e for e in edges if e.edge_type == "RELATES_TO"]
    assert len(relates) == 2
    targets = {e.target_fqn: e for e in relates}
    assert ticket_fqn(_PID, _PROVIDER, "99") in targets
    assert ticket_fqn(_PID, _PROVIDER, "7") in targets
    assert targets[ticket_fqn(_PID, _PROVIDER, "99")].properties["kind"] == "blocks"
    # Every relation edge originates from this ticket.
    assert all(e.source_fqn == ticket_fqn(_PID, _PROVIDER, "42") for e in relates)


def test_metadata_stored_as_string_props() -> None:
    # Display metadata is denormalised onto the node as string props (Neo4j node
    # props are map<string, string>), so numeric fields arrive stringified.
    ticket = _ticket(
        category="Payments",
        done_ratio=40,
        estimated_hours=8.5,
        spent_hours=2.25,
        start_date="2026-07-07",
        due_date="2026-07-14",
    )
    nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, ticket)
    props = next(n for n in nodes if n.label == "Ticket").properties
    assert props["category"] == "Payments"
    assert props["done_ratio"] == "40"
    assert props["estimated_hours"] == "8.5"
    assert props["spent_hours"] == "2.25"
    assert props["start_date"] == "2026-07-07"
    assert props["due_date"] == "2026-07-14"


def test_journals_and_attachments_stored_as_json_strings() -> None:
    ticket = _ticket(
        journals=[
            TicketJournalEntry(
                author="Alice",
                notes="reproduced on staging",
                changes=["status_id: 1 -> 2"],
                created_on=Timestamp(seconds=1_600_050_000),
            ),
        ],
        attachments=[
            TicketAttachment(
                filename="trace.log",
                filesize=20480,
                content_url="https://redmine.example.com/attachments/download/11/trace.log",
                description="server trace",
                author="Alice",
                created_on=Timestamp(seconds=1_600_060_000),
            ),
        ],
    )
    nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, ticket)
    props = next(n for n in nodes if n.label == "Ticket").properties

    journals = json.loads(props["journals"])
    assert isinstance(journals, list) and len(journals) == 1
    assert journals[0]["author"] == "Alice"
    assert journals[0]["notes"] == "reproduced on staging"
    assert journals[0]["changes"] == ["status_id: 1 -> 2"]
    assert journals[0]["created_on"].startswith("2020-09-14T")

    attachments = json.loads(props["attachments"])
    assert isinstance(attachments, list) and len(attachments) == 1
    assert attachments[0]["filename"] == "trace.log"
    assert attachments[0]["filesize"] == 20480
    assert attachments[0]["content_url"].endswith("/11/trace.log")
    assert attachments[0]["description"] == "server trace"
    assert attachments[0]["author"] == "Alice"
    assert attachments[0]["created_on"].startswith("2020-09-14T")


def test_empty_journals_and_attachments_are_valid_json_arrays() -> None:
    # A bare ticket still stores parseable "[]" — the detail read parses it back.
    nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, _ticket())
    props = next(n for n in nodes if n.label == "Ticket").properties
    assert json.loads(props["journals"]) == []
    assert json.loads(props["attachments"]) == []


def test_the_tracker_s_closed_flag_is_stored_in_the_graph_s_boolean_spelling() -> None:
    """``status_is_closed`` crosses a ``map<string, string>``, so it is stored the way every graph
    reader spells a boolean — ``"true"`` / ``"false"``, never Python's ``"True"`` / ``"False"``.

    Written with ``str(bool)`` until 2026-09-28: an open ticket's ``"False"`` is a non-empty string,
    so a reader asking "is it closed?" by truthiness answered yes. On the local stand that put
    ``closed="true"`` in front of the distillation agent for all 618 open GitHub issues.
    """
    for is_closed, stored in ((False, "false"), (True, "true")):
        ticket = _ticket(status="Open", status_id=1, status_is_closed=is_closed)
        nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, ticket)
        props = next(n for n in nodes if n.label == "Ticket").properties
        assert props["status_is_closed"] == stored, (is_closed, props["status_is_closed"])


def test_empty_optional_properties_are_dropped() -> None:
    ticket = _ticket(priority="", assignee="", description="", created_on=Timestamp())
    nodes, _ = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, _BASE_URL, ticket)
    ticket_node = next(n for n in nodes if n.label == "Ticket")
    # Empty strings and the zero timestamp are omitted, not stored as "".
    assert "priority" not in ticket_node.properties
    assert "assignee" not in ticket_node.properties
    assert "description" not in ticket_node.properties
    assert "created_on" not in ticket_node.properties
    # ...but the substantive fields remain.
    assert ticket_node.properties["subject"] == "Login fails"
    assert ticket_node.properties["distill_state"] == "pending"
