"""An overlay's stub never marks a real node, and a real row clears a stub's mark (KR-17).

A branch overlay is recomputed by its `rescan` set only, so a pass writes the changed files' nodes
and, for the unchanged end of an edge it keeps, a STUB: ``{overlay_stub: 'true'}`` and nothing else
(`storage.overlay_difference`). In the store that row was a MERGE with ``SET n += props`` — and a real
node an EARLIER pass wrote for that end took the mark. Every reader of a line then drops the node as
a husk (`claims.symbols_on_line`), so a symbol the branch holds unchanged reads as gone, its position
as moved, and the sweep asked the model about it (`borrowed_code_differs`). Measured on the stand
2026-10-23: 1 153 real nodes carried the mark on one release line's overlay, 79 060 across
ai_council's overlays (KR-17, «Probe 2026-10-23»). The reverse order leaked too: a real row over an
earlier stub kept the mark, because ``SET +=`` removes no key it is not handed.

This holds the writer's three hops — the row the analysis builds, the document that carries it, and
the write graph-service picks for it. The store itself is held on a real Neo4j in
`tests/integration/test_an_overlay_stub_never_marks_a_real_node_neo4j.py`.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_shared.graph_batch import BatchPayloadError, NodeRow, batch_upsert_requests, decode_rows
from analysis_worker import task_local
from analysis_worker.storage import OVERLAY_STUB_PROPERTY, MergedGraph, overlay_row
from graph_service import graph_primitive_rpcs
from graph_service.servicer import GraphServiceImpl

PID = "p1"
OVERLAY = f"{PID}::overlay/branch/r/feature"


def _stub(fqn: str) -> NodeData:
    return NodeData(fqn=fqn, label="Function", properties={OVERLAY_STUB_PROPERTY: "true"})


def _real(fqn: str, path: str) -> NodeData:
    return NodeData(fqn=fqn, label="Function", properties={"file_path": path, "ast_fingerprint": "fa1"})


class TestTheRowTheAnalysisBuilds:
    def test_a_stub_is_written_only_where_no_node_stands(self) -> None:
        row = overlay_row(_stub(f"{OVERLAY}::python_function/a.fa"), OVERLAY)

        assert row.create_only, "a stub kept only so an edge has an end must never write onto a node"
        assert row.properties[OVERLAY_STUB_PROPERTY] == "true"
        assert OVERLAY_STUB_PROPERTY not in row.absent_properties

    def test_a_real_node_says_it_is_no_stub(self) -> None:
        row = overlay_row(_real(f"{OVERLAY}::python_function/a.fa", "a.py"), OVERLAY)

        assert not row.create_only
        assert OVERLAY_STUB_PROPERTY in row.absent_properties, (
            "a real row over an earlier stub must clear its mark — SET += removes no key it is not handed"
        )
        assert row.properties["ast_fingerprint"] == "fa1"


class TestTheDocumentCarriesIt:
    def test_create_only_travels_and_is_read_back(self) -> None:
        sent = NodeRow(fqn="f", label="Function", project_id=PID, properties={"x": "1"}, create_only=True)

        (request,) = batch_upsert_requests(nodes=[sent])
        (node,), _ = decode_rows(request.rows)

        assert node.create_only
        assert json.loads(request.rows)["nodes"][0]["create_only"] is True

    def test_a_plain_row_carries_no_flag(self) -> None:
        (request,) = batch_upsert_requests(nodes=[NodeRow(fqn="f", label="Function", project_id=PID)])

        assert "create_only" not in json.loads(request.rows)["nodes"][0]

    def test_a_row_that_both_creates_only_and_never_creates_is_refused(self) -> None:
        both = NodeRow(fqn="f", label="Function", project_id=PID, existing_only=True, create_only=True)

        with pytest.raises(BatchPayloadError, match="create_only"):
            batch_upsert_requests(nodes=[both])

    @pytest.mark.parametrize("value", ["true", 1])
    def test_a_flag_that_is_not_a_boolean_is_refused(self, value: object) -> None:
        document = {"nodes": [{"fqn": "f", "label": "Function", "create_only": value}], "edges": []}

        with pytest.raises(BatchPayloadError, match="create_only"):
            decode_rows(json.dumps(document).encode())

    def test_a_document_saying_both_is_refused(self) -> None:
        document = {"nodes": [{"fqn": "f", "label": "Function", "create_only": True, "existing_only": True}]}

        with pytest.raises(BatchPayloadError, match="create_only"):
            decode_rows(json.dumps(document).encode())


class _Repo:
    """Records which write each row reached; create-only rows find what MERGE already wrote."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    async def batch_upsert(self, label: str, nodes: list[dict[str, Any]]) -> int:
        self.calls.append(("merge", [n["fqn"] for n in nodes]))
        return len(nodes)

    async def batch_update_existing(self, label: str, nodes: list[dict[str, Any]]) -> int:
        self.calls.append(("stamp", [n["fqn"] for n in nodes]))
        return len(nodes)

    async def batch_create_edges(self, rel_type: str, edges: list[dict[str, Any]]) -> int:
        return len(edges)


class TestTheWriteGraphServicePicks:
    async def test_a_create_only_row_reaches_the_create_absent_write_after_the_merges(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _Repo()

        async def create_absent(on: _Repo, label: str, nodes: list[dict[str, Any]]) -> int:
            on.calls.append(("create_absent", [n["fqn"] for n in nodes]))
            return len(nodes)

        monkeypatch.setattr(graph_primitive_rpcs, "create_absent_nodes", create_absent)
        rows = [
            NodeRow(fqn="stub", label="Function", project_id=OVERLAY, create_only=True),
            NodeRow(fqn="real", label="Function", project_id=OVERLAY),
        ]

        written = 0
        for request in batch_upsert_requests(nodes=rows):
            written += (await GraphServiceImpl(repository=repo).batch_upsert(request)).upserted_nodes  # type: ignore[arg-type]

        assert repo.calls == [("merge", ["real"]), ("create_absent", ["stub"])]
        assert written == 2


class TestTheOverlayWrite:
    async def test_store_task_overlay_sends_the_rows_overlay_row_builds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent: list[NodeRow] = []

        async def _upsert(_stub: object, *, nodes: list[NodeRow] = (), edges: list[object] = ()) -> object:  # type: ignore[assignment]
            sent.extend(nodes)

        async def _close(_channel: object) -> None:
            return None

        monkeypatch.setattr(task_local, "upsert_rows", _upsert)
        monkeypatch.setattr(task_local, "create_stub", lambda *_a, **_k: (object(), object()))
        monkeypatch.setattr(task_local, "close_channel_safely", _close)
        fa, fb = f"{PID}::python_function/a.fa", f"{PID}::python_function/b.fb"
        graph = MergedGraph(
            nodes=[_real(fa, "a.py"), _real(fb, "b.py")],
            edges=[EdgeData(source_fqn=fb, target_fqn=fa, edge_type="CALLS")],
        )

        await task_local.store_task_overlay(graph, project_id=PID, overlay_id=OVERLAY, changed_paths=["b.py"])

        by_end = {row.fqn.rsplit(".", 1)[-1]: row for row in sent}
        assert by_end["fa"].create_only, "the unchanged end is a stub, and a stub only creates"
        assert not by_end["fb"].create_only
        assert OVERLAY_STUB_PROPERTY in by_end["fb"].absent_properties

