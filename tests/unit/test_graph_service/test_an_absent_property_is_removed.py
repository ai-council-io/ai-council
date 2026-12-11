"""graph-service turns a property the producer names ABSENT into a Cypher `null`, which removes it.

The write is `SET n += $properties`; a map entry whose value is `null` REMOVES the key (measured
against a real Neo4j in `tests/integration/test_an_absent_property_is_removed_neo4j.py`). So the
servicer's whole job here is to put `None` under every absent key before the repository runs —
with two exceptions it must never let through:

* `fqn` and `project_id` are the node's identity and its tenant boundary. No producer statement
  may remove them: a node without `project_id` falls out of every project-scoped read at once.
* a key the same request both SENDS and calls absent is a producer defect; the value wins, because
  dropping a value on a contradiction is the one outcome that loses information.

Both write RPCs (`UpsertNode`, `BatchUpsert`) apply the same rule — they share one helper.

The producer half is `tests/unit/test_analysis_worker/test_absence_reaches_the_graph.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import UpsertNodeRequest
from ai_council_shared.graph_batch import NodeRow, batch_upsert_requests
from graph_service.servicer import GraphServiceImpl


class _Repo:
    """Records what reaches the repository — the last hop before Cypher."""

    def __init__(self) -> None:
        self.batch: list[dict[str, Any]] = []
        self.single: list[dict[str, Any]] = []

    async def batch_upsert(self, label: str, nodes: list[dict[str, Any]]) -> int:
        self.batch.extend(nodes)
        return len(nodes)

    async def batch_create_edges(self, rel_type: str, edges: list[dict[str, Any]]) -> int:
        return len(edges)

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any]:
        self.single.append(properties)
        return {"fqn": fqn}


def _servicer(repo: _Repo) -> GraphServiceImpl:
    return GraphServiceImpl(repository=repo)  # type: ignore[arg-type]


def _node(absent: list[str], **properties: str) -> UpsertNodeRequest:
    return UpsertNodeRequest(
        fqn=Fqn(value="p::quality/security"), label="QualityScore", project_id="p",
        properties=dict(properties), absent_properties=absent,
    )


async def _through_batch(node: UpsertNodeRequest) -> dict[str, Any]:
    repo = _Repo()
    row = NodeRow(
        fqn=node.fqn.value, label=node.label, project_id=node.project_id,
        properties=dict(node.properties), absent_properties=tuple(node.absent_properties),
    )
    (request,) = batch_upsert_requests(nodes=[row])
    await _servicer(repo).batch_upsert(request)
    return repo.batch[0]["properties"]


async def _through_single(node: UpsertNodeRequest) -> dict[str, Any]:
    repo = _Repo()
    await _servicer(repo).upsert_node(node)
    return repo.single[0]


_ROADS = [_through_batch, _through_single]


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS, ids=["BatchUpsert", "UpsertNode"])
class TestAbsenceBecomesNull:
    async def test_an_absent_key_reaches_the_store_as_null(self, road: Any) -> None:
        props = await road(_node(["score"], attribute="security"))
        assert "score" in props, "the absent key never reached the store, so nothing removes it"
        assert props["score"] is None
        assert props["attribute"] == "security"

    async def test_nothing_absent_changes_nothing(self, road: Any) -> None:
        """The control: without an absence the write is exactly what it always was."""
        props = await road(_node([], score="0.5"))
        assert props == {"score": "0.5", "project_id": "p"}

    async def test_identity_keys_are_never_removed(self, road: Any) -> None:
        props = await road(_node(["project_id", "fqn", "score"]))
        assert props["project_id"] == "p"
        assert "fqn" not in props
        assert props["score"] is None

    async def test_a_key_both_sent_and_absent_keeps_its_value(self, road: Any) -> None:
        props = await road(_node(["score"], score="0.5"))
        assert props["score"] == "0.5"
