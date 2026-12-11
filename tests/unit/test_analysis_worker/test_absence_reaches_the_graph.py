"""A property a producer says is ABSENT leaves the graph — it is not written as the string "null".

Why this is a contract and not a detail. The graph writes nodes with `SET n += $properties`, a MERGE
of maps: a key the producer merely OMITS keeps whatever an earlier analysis stored. So a metric that
stops being measurable ("not measured" after the fix to Java type hints, say) could never reach a
node that once held a number — the old number stayed, and the reader went on trusting it. And a
`None` that did reach the writer travelled as `json.dumps(None)`, the four-character string "null",
which every reader takes for a value.

The producer half, held here:

* `node_row` lists every key whose value is `None` in `absent_properties` and never in
  `properties`;
* `stringify_properties` never renders `None` — and there is ONE of it: `storage` carried a second
  copy beside `serialization`'s, two rules for one idea;
* an edge property that is `None` is left out (edges carry no absence channel; nothing needs one).

The graph-service half is `tests/unit/test_graph_service/test_an_absent_property_is_removed.py`, and
the store's own behaviour — `SET n += {k: null}` removes `k` — is measured against a real Neo4j in
`tests/integration/test_an_absent_property_is_removed_neo4j.py`.
"""

from __future__ import annotations

from ai_council_plugins.context import EdgeData, NodeData
from analysis_worker import serialization, storage
from analysis_worker.storage import edge_row, node_row


def _node(**properties: object) -> NodeData:
    return NodeData(fqn="p::quality/security", label="QualityScore", properties=dict(properties))


class TestNoneTravelsAsAbsence:
    def test_a_none_property_is_named_absent_and_not_sent(self) -> None:
        request = node_row(_node(score=None, attribute="security"), "p")
        assert "score" not in request.properties
        assert list(request.absent_properties) == ["score"]
        assert request.properties["attribute"] == "security"

    def test_nothing_absent_means_an_empty_list(self) -> None:
        """The control: a node with every value present says nothing is absent."""
        request = node_row(_node(score=0.5), "p")
        assert list(request.absent_properties) == []
        assert request.properties["score"] == "0.5"

    def test_no_value_is_ever_the_string_null(self) -> None:
        request = node_row(_node(score=None, evidence=None, name="x"), "p")
        assert "null" not in request.properties.values()
        assert sorted(request.absent_properties) == ["evidence", "score"]

    def test_the_identity_keys_are_never_reported_absent(self) -> None:
        """`project_id` is stamped by the writer itself; a `None` from a plugin cannot unset it."""
        request = node_row(_node(project_id=None, score=1), "p")
        assert request.properties["project_id"] == "p"
        assert "project_id" not in request.absent_properties


class TestStringifyHasOneRule:
    def test_none_is_not_rendered(self) -> None:
        assert serialization.stringify_properties({"a": None, "b": 1}) == {"b": "1"}

    def test_there_is_one_implementation(self) -> None:
        assert storage.stringify_properties is serialization.stringify_properties

    def test_an_edge_property_that_is_none_is_left_out(self) -> None:
        edge = EdgeData(
            source_fqn="p::a", target_fqn="p::b", edge_type="CALLS",
            properties={"line": None, "resolution": "unique"},
        )
        request = edge_row(edge)
        assert "line" not in request.properties
        assert request.properties["resolution"] == "unique"
