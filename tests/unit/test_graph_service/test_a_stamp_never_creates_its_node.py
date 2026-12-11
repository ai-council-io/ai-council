"""A stamp row reaches the update-only write, never the MERGE (graph_batch `existing_only`).

The ticket sweep stamps a ticket's distillation state onto its `:Ticket` node. It did that with a
MERGE of a partial node, so on 2026-10-01 the stand held 16 husks — `{project_id, distill_state,
fqn, knowledge_fqn}`, no subject, no body — for tickets whose projection had never been written,
and the Tickets page listed them first as "(no subject)", badged "Distilled". A stamp has to be
the kind of write that cannot create what it annotates; this holds the servicer's half of that:
which repository write each row reaches, in which order, and what the answer counts.
"""

from __future__ import annotations

import json
from typing import Any

from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest
from ai_council_shared.graph_batch import NodeRow, batch_upsert_requests
from graph_service.servicer import GraphServiceImpl


class _Repo:
    """Records which write each row reached; stamps find only the nodes in `existing`."""

    def __init__(self, existing: tuple[str, ...] = ()) -> None:
        self.existing = set(existing)
        self.calls: list[tuple[str, str, list[str]]] = []
        self.stamped_props: list[dict[str, Any]] = []

    async def batch_upsert(self, label: str, nodes: list[dict[str, Any]]) -> int:
        self.calls.append(("merge", label, [node["fqn"] for node in nodes]))
        self.existing |= {node["fqn"] for node in nodes}
        return len({node["fqn"] for node in nodes})

    async def batch_update_existing(self, label: str, nodes: list[dict[str, Any]]) -> int:
        self.calls.append(("stamp", label, [node["fqn"] for node in nodes]))
        self.stamped_props += [node["properties"] for node in nodes]
        return len({node["fqn"] for node in nodes if node["fqn"] in self.existing})

    async def batch_create_edges(self, rel_type: str, edges: list[dict[str, Any]]) -> int:
        return 0


def _servicer(repo: _Repo) -> GraphServiceImpl:
    return GraphServiceImpl(repository=repo)  # type: ignore[arg-type]


def _ticket(number: int) -> NodeRow:
    return NodeRow(
        fqn=f"pid::ticket/github/{number}", label="Ticket", project_id="pid",
        properties={"external_id": str(number), "subject": f"Ticket {number}"},
    )


def _stamp(number: int) -> NodeRow:
    return NodeRow(
        fqn=f"pid::ticket/github/{number}", label="Ticket", project_id="pid",
        properties={"distill_state": "distilled", "knowledge_fqn": f"pid::knowledge/note/{number}"},
        existing_only=True,
    )


async def test_a_stamp_reaches_the_update_only_write_and_counts_what_it_found() -> None:
    repo = _Repo(existing=("pid::ticket/github/22",))
    servicer = _servicer(repo)

    written = 0
    for request in batch_upsert_requests(nodes=[_stamp(22), _stamp(25)]):
        written += (await servicer.batch_upsert(request)).upserted_nodes

    assert repo.calls == [
        ("stamp", "Ticket", ["pid::ticket/github/22", "pid::ticket/github/25"]),
    ], "a stamp must never reach the MERGE"
    assert written == 1, "#25 has no node: nothing created for it, nothing counted"


async def test_the_stamp_carries_its_properties_and_its_project() -> None:
    repo = _Repo(existing=("pid::ticket/github/22",))

    for request in batch_upsert_requests(nodes=[_stamp(22)]):
        await _servicer(repo).batch_upsert(request)

    assert repo.stamped_props == [{
        "distill_state": "distilled",
        "knowledge_fqn": "pid::knowledge/note/22",
        "project_id": "pid",
    }]


async def test_in_one_document_the_merge_runs_before_the_stamp() -> None:
    # Senders never mix the two (`batch_upsert_requests` keeps them apart), but the server must
    # not depend on that: a stamp on a node the same request creates lands on it.
    document = json.dumps({
        "nodes": [
            {"fqn": "pid::ticket/github/7", "label": "Ticket", "project_id": "pid",
             "properties": {"distill_state": "distilled"}, "existing_only": True},
            {"fqn": "pid::ticket/github/7", "label": "Ticket", "project_id": "pid",
             "properties": {"subject": "Seven"}},
        ],
        "edges": [],
    }).encode()
    repo = _Repo()

    response = await _servicer(repo).batch_upsert(BatchUpsertRequest(rows=document))

    assert [call[0] for call in repo.calls] == ["merge", "stamp"]
    assert response.upserted_nodes == 2
