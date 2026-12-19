"""Tests for vector lifecycle around the storage module's graph cleanups.

Neither the full store's node sweep (`_sweep_layer_nodes`, held in
`test_a_layer_store_sweeps_its_nodes_after_the_write.py`) nor the incremental cleanup
(`_cleanup_affected_nodes`) touches vectors: `_store_vectors` reconciles them by content hash.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY
from ai_council_shared.vector_collections import CODE_ELEMENTS
from ai_council_shared.vector_point_ids import analysis_point_id
from analysis_worker.edge_sweep import _sweep_layer_edges
from analysis_worker.storage import (
    LABEL_TO_COLLECTION,
    LAYER_CLEANUP_LABELS,
    LAYER_EDGE_SPECS,
    VECTORIZABLE_LABELS,
    _cleanup_affected_nodes,
)

from tests.graph_query_doubles import keyset_page, query_reply
from tests.vector_hash_doubles import hash_page

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_graph_stub() -> MagicMock:
    """Graph service stub that returns FQN lists from query()."""
    stub = MagicMock()
    stub.query = AsyncMock(return_value=query_reply())
    return stub


def _pages_of(collection: str, pages: list[Any]) -> Any:  # noqa: ANN401
    """A `list_point_hashes` side effect serving ``pages`` in turn for ``collection`` and an
    empty listing for every other: a full sync lists each collection the graph pass owns."""

    remaining = list(pages)

    async def _answer(request: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        if request.collection_name != collection:
            return hash_page()
        page = remaining.pop(0)
        if isinstance(page, BaseException):
            raise page
        return page

    return _answer


# ---------------------------------------------------------------------------
# _cleanup_affected_nodes: vector cleanup during incremental analysis
# ---------------------------------------------------------------------------


class TestCleanupAffectedNodesGraphOnly:
    """``_cleanup_affected_nodes`` deletes only Neo4j nodes now. Vector lifecycle
    for native entities (patterns/smells) is owned by the post-pipeline merged-
    graph pass (``vectorize_project_from_graph`` full_sync) — it re-embeds
    changed nodes and prunes any whose graph node is gone. So incremental
    cleanup must NOT open a vector stub or delete vectors itself."""

    @pytest.mark.asyncio
    async def test_smells_delete_graph_only_no_vectors(
        self, mock_graph_stub: MagicMock,
    ) -> None:
        """L8_smells incremental: DETACH DELETE in Neo4j, never touch vectors."""
        with patch("analysis_worker.storage._create_vector_stub") as mock_create:
            await _cleanup_affected_nodes(
                mock_graph_stub, "proj-1", "L8_smells", {"pkg.mod.MyClass"},
            )
        # No vector work at all — and exactly the single graph DETACH DELETE
        # (the pre-deletion FQN pre-query that only fed vector cleanup is gone).
        mock_create.assert_not_called()
        assert mock_graph_stub.query.await_count == 1

    @pytest.mark.asyncio
    async def test_patterns_delete_graph_only_no_vectors(
        self, mock_graph_stub: MagicMock,
    ) -> None:
        """L5_patterns incremental: DETACH DELETE in Neo4j, never touch vectors."""
        with patch("analysis_worker.storage._create_vector_stub") as mock_create:
            await _cleanup_affected_nodes(
                mock_graph_stub, "proj-1", "L5_patterns", {"pkg.mod.Controller"},
            )
        mock_create.assert_not_called()
        assert mock_graph_stub.query.await_count == 1

    @pytest.mark.asyncio
    async def test_cleanup_affected_empty_fqns_skips_everything(
        self, mock_graph_stub: MagicMock,
    ) -> None:
        """Empty affected_fqns should skip both vector and Neo4j cleanup."""
        with patch(
            "analysis_worker.storage._create_vector_stub",
        ) as mock_create:
            await _cleanup_affected_nodes(
                mock_graph_stub, "proj-1", "L8_smells", set(),
            )

        mock_create.assert_not_called()
        mock_graph_stub.query.assert_not_called()


# ---------------------------------------------------------------------------
# Non-vectorizable layers
# ---------------------------------------------------------------------------


class TestNonVectorizableLayers:
    """Layers with labels NOT in VECTORIZABLE_LABELS should skip vector cleanup."""

    def test_l0_labels_not_vectorizable(self) -> None:
        """File and Directory are not in VECTORIZABLE_LABELS."""
        for label in LAYER_CLEANUP_LABELS.get("L0_filesystem", []):
            assert label not in VECTORIZABLE_LABELS

    def test_l0_stack_labels_not_vectorizable(self) -> None:
        """Technology is not in VECTORIZABLE_LABELS."""
        for label in LAYER_CLEANUP_LABELS.get("L0_stack", []):
            assert label not in VECTORIZABLE_LABELS

    def test_all_vectorizable_labels_have_collection_mapping(self) -> None:
        """Every VECTORIZABLE_LABELS entry must exist in LABEL_TO_COLLECTION."""
        for label in VECTORIZABLE_LABELS:
            assert label in LABEL_TO_COLLECTION, f"{label} missing from LABEL_TO_COLLECTION"


# ---------------------------------------------------------------------------
# _store_vectors: content-hash sync (skip unchanged, prune removed)
# ---------------------------------------------------------------------------


class TestStoreVectorsContentHashSync:
    """``_store_vectors`` must re-embed only new/changed nodes and prune the
    vectors of removed ones — so a no-op re-analysis embeds nothing."""

    @pytest.fixture()
    def _vec_stub(self) -> AsyncMock:
        from ai_council_proto.ai_council.vector.v1 import (
            DeletePointsResponse,
            UpsertResponse,
        )

        stub = AsyncMock()
        stub.upsert = AsyncMock(return_value=UpsertResponse())
        stub.delete_points = AsyncMock(return_value=DeletePointsResponse(deleted_count=0))
        stub.list_point_hashes = AsyncMock(return_value=hash_page())
        return stub

    @staticmethod
    def _upserted_ids(stub: AsyncMock) -> list[str]:
        return [p.id for c in stub.upsert.call_args_list for p in c[0][0].points]

    @pytest.mark.asyncio
    async def test_skips_unchanged_and_prunes_removed(self, _vec_stub: AsyncMock) -> None:
        import uuid

        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import (
            _embed_text_hash,
            _store_vectors,
            node_to_text,
        )

        keep = NodeData(fqn="pkg.Keep", label="Class", properties={"name": "Keep"})
        new = NodeData(fqn="pkg.New", label="Class", properties={"name": "New"})
        keep_id = analysis_point_id("pkg.Keep", "Class")
        keep_hash = _embed_text_hash(node_to_text(keep), CODE_ELEMENTS)
        # Qdrant canonicalises the 32-hex id into a dashed UUID — the existing
        # point reports it that way; the skip must still match.
        keep_id_stored = str(uuid.UUID(keep_id))
        removed_id_stored = str(uuid.UUID("f" * 32))  # node gone this run

        _vec_stub.list_point_hashes = AsyncMock(return_value=hash_page({
            keep_id_stored: keep_hash, removed_id_stored: "stale",
        }))

        with (
            patch("analysis_worker.storage.create_stub", return_value=(_vec_stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [keep, new], full_sync=True)

        upserted = self._upserted_ids(_vec_stub)
        assert analysis_point_id("pkg.New", "Class") in upserted   # new → embedded
        assert keep_id not in upserted                              # unchanged → skipped

        pruned = [pid for c in _vec_stub.delete_points.call_args_list for pid in c[0][0].point_ids]
        assert removed_id_stored in pruned                          # removed → pruned (raw id)

    @pytest.mark.asyncio
    async def test_incremental_upserts_all_without_listing(self, _vec_stub: AsyncMock) -> None:
        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import _store_vectors

        node = NodeData(fqn="pkg.A", label="Class", properties={"name": "A"})
        with (
            patch("analysis_worker.storage.create_stub", return_value=(_vec_stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [node], full_sync=False)

        _vec_stub.list_point_hashes.assert_not_called()
        _vec_stub.delete_points.assert_not_called()
        assert len(self._upserted_ids(_vec_stub)) == 1

    @pytest.mark.asyncio
    async def test_hash_listing_walks_all_pages(self, _vec_stub: AsyncMock) -> None:
        """Multi-page hash listing: the skip decision must see hashes from
        EVERY page, not just the first — pins the pagination loop."""
        import uuid

        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import (
            _embed_text_hash,
            _store_vectors,
            node_to_text,
        )

        first = NodeData(fqn="pkg.First", label="Class", properties={"name": "First"})
        second = NodeData(fqn="pkg.Second", label="Class", properties={"name": "Second"})
        pages = [
            hash_page({
                str(uuid.UUID(analysis_point_id("pkg.First", "Class"))):
                    _embed_text_hash(node_to_text(first), CODE_ELEMENTS),
            }, next_page_offset="cursor-2"),
            hash_page({
                str(uuid.UUID(analysis_point_id("pkg.Second", "Class"))):
                    _embed_text_hash(node_to_text(second), CODE_ELEMENTS),
            }),
        ]
        _vec_stub.list_point_hashes = AsyncMock(side_effect=_pages_of(CODE_ELEMENTS, pages))

        with (
            patch("analysis_worker.storage.create_stub", return_value=(_vec_stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [first, second], full_sync=True)

        code_calls = [
            c[0][0] for c in _vec_stub.list_point_hashes.await_args_list
            if c[0][0].collection_name == CODE_ELEMENTS
        ]
        assert len(code_calls) == 2
        # Second call carries the first page's cursor.
        assert code_calls[1].page_offset == "cursor-2"
        # Both nodes were listed unchanged across the two pages → nothing embeds.
        assert self._upserted_ids(_vec_stub) == []

    @pytest.mark.asyncio
    async def test_partial_listing_reembeds_unseen_and_never_prunes_them(
        self, _vec_stub: AsyncMock,
    ) -> None:
        """A page failure after retries degrades to a PARTIAL map: points from
        the successful pages keep their skip/prune semantics; unseen points
        are re-embedded (idempotent) and are never prune candidates."""
        import uuid

        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import (
            _embed_text_hash,
            _store_vectors,
            node_to_text,
        )

        seen = NodeData(fqn="pkg.Seen", label="Class", properties={"name": "Seen"})
        unseen = NodeData(fqn="pkg.Unseen", label="Class", properties={"name": "Unseen"})
        removed_id_stored = str(uuid.UUID("f" * 32))
        page_one = hash_page({
            str(uuid.UUID(analysis_point_id("pkg.Seen", "Class"))):
                _embed_text_hash(node_to_text(seen), CODE_ELEMENTS),
            removed_id_stored: "stale",
        }, next_page_offset="cursor-2")
        # Page 2 fails permanently (non-transient → no retry burn).
        _vec_stub.list_point_hashes = AsyncMock(
            side_effect=_pages_of(CODE_ELEMENTS, [page_one, ValueError("boom")]),
        )

        with (
            patch("analysis_worker.storage.create_stub", return_value=(_vec_stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [seen, unseen], full_sync=True)

        upserted = self._upserted_ids(_vec_stub)
        assert analysis_point_id("pkg.Seen", "Class") not in upserted  # page-1 skip works
        assert analysis_point_id("pkg.Unseen", "Class") in upserted   # unseen → re-embed
        # Prune candidates come only from LISTED pages — the stale page-1
        # point is pruned; nothing unseen can be pruned by construction.
        pruned = [pid for c in _vec_stub.delete_points.call_args_list for pid in c[0][0].point_ids]
        assert pruned == [removed_id_stored]

    @pytest.mark.asyncio
    async def test_a_page_from_a_vector_service_before_adr_219_is_a_partial_listing(
        self, _vec_stub: AsyncMock,
    ) -> None:
        """An older vector-service fills `points` and leaves `hashes` empty: the page cannot be read, and
        the listing degrades exactly as for a page that failed — every node re-embeds, nothing is pruned.
        Read as "no points" it would be the same re-embed, but a later page could then make a point look
        stale that the unreadable page held."""
        from ai_council_plugins.context import NodeData
        from ai_council_proto.ai_council.vector.v1 import ListPointHashesResponse
        from analysis_worker.storage import _store_vectors

        node = NodeData(fqn="pkg.Svc", label="Class", properties={"name": "Svc"})
        _vec_stub.list_point_hashes = AsyncMock(return_value=ListPointHashesResponse())

        with (
            patch("analysis_worker.storage.create_stub", return_value=(_vec_stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [node], full_sync=True)

        assert self._upserted_ids(_vec_stub) == [analysis_point_id("pkg.Svc", "Class")]
        _vec_stub.delete_points.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_more_uploads_are_in_flight_than_the_bound(self, _vec_stub: AsyncMock) -> None:
        """The offer waits for an upload slot, so a reader faster than the embedder never queues the
        project's points in memory — at most `_UPSERTS_IN_FLIGHT` batches are being sent at once."""
        import asyncio

        import analysis_worker.storage as storage_mod
        from ai_council_plugins.context import NodeData
        from ai_council_proto.ai_council.vector.v1 import UpsertResponse
        from analysis_worker.storage import _store_vectors

        in_flight = peak = 0

        async def slow_upsert(_request: Any, **_kw: Any) -> UpsertResponse:  # noqa: ANN401
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return UpsertResponse()

        _vec_stub.upsert = AsyncMock(side_effect=slow_upsert)
        nodes = [NodeData(fqn=f"pkg.C{i}", label="Class", properties={"name": f"C{i}"}) for i in range(40)]

        with (
            patch.object(storage_mod, "VECTOR_BATCH_SIZE", 2),
            patch("analysis_worker.storage.create_stub", return_value=(_vec_stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            written = await _store_vectors("proj-1", nodes, full_sync=False)

        assert written == 40
        assert peak == storage_mod._UPSERTS_IN_FLIGHT, f"{peak} uploads were in flight at once"


# ---------------------------------------------------------------------------
# vectorize_project_from_graph: embed from MERGED graph nodes (post-pipeline)
# ---------------------------------------------------------------------------


def _label_routed_graph_stub(
    records_by_label: dict[str, list[dict[str, Any]]],
) -> AsyncMock:
    """Graph stub that answers the vector pass's page query like Neo4j would.

    ``vectorize_project_from_graph`` reads every vectorized label at once, a keyset page at a time
    (ADR-220): the fake serves the rows of every label past ``$after`` — narrowed to ``$fqns`` when the
    pass is scoped — in `keyset_page`'s shape, pages of the module's ``_VECTORIZE_PAGE_SIZE``.
    """
    import analysis_worker.storage as storage_mod

    rows = [{**row, "label": label} for label, records in records_by_label.items() for row in records]
    graph_stub = AsyncMock()

    async def query(req: Any) -> Any:  # noqa: ANN401
        scope = json.loads(req.parameters["fqns"]) if "fqns" in req.parameters else None
        served = [row for row in rows if scope is None or row["fqn"] in scope]
        return keyset_page(served, "fqn", req.parameters["after"], storage_mod._VECTORIZE_PAGE_SIZE)

    graph_stub.query = AsyncMock(side_effect=query)
    return graph_stub


def _routed(graph: Any, vectors: Any) -> Any:  # noqa: ANN401
    """`create_stub` answering graph-service's stub with *graph* and vector-service's with *vectors*."""
    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub

    return lambda cls, *_a, **_kw: ((graph if cls is GraphServiceStub else vectors), MagicMock())


def _vector_service() -> AsyncMock:
    """vector-service holding nothing for the project, recording what it is sent."""
    from ai_council_proto.ai_council.vector.v1 import DeletePointsResponse, UpsertResponse

    stub = AsyncMock()
    stub.upsert = AsyncMock(return_value=UpsertResponse())
    stub.delete_points = AsyncMock(return_value=DeletePointsResponse(deleted_count=0))
    stub.list_point_hashes = AsyncMock(return_value=hash_page())
    return stub


def _upserted(vectors: AsyncMock) -> list[Any]:
    return [point for call in vectors.upsert.await_args_list for point in call.args[0].points]


class TestVectorizeProjectFromGraph:
    """The post-pipeline pass reads each entity's accumulated props from Neo4j
    and embeds ONCE from the merged node — so the text carries every layer's
    contribution, not one layer's fragment. The scan is paginated per label
    (keyset on ``n.fqn``): a whole-project unary pull truncated mid-message on
    large graphs (grpclib "Received less data than expected"). Each page's nodes
    go to vector-service as they arrive (ADR-219), so what the pass did is read
    off the points vector-service was sent."""

    @pytest.mark.asyncio
    async def test_builds_nodes_from_merged_props_and_full_syncs(self) -> None:
        from analysis_worker.storage import vectorize_project_from_graph

        # Graph returns a Class with name+signature (merged from L3) plus a
        # property the node does not have — NULL, which must be dropped, not embedded.
        graph_stub = _label_routed_graph_stub({
            "Class": [
                {
                    "fqn": "pkg.Svc",
                    "name": "Svc", "signature": "class Svc",
                    "description": None, "file_path": "svc.py",
                },
            ],
        })
        vectors = _vector_service()

        with (
            patch("analysis_worker.storage.create_stub", side_effect=_routed(graph_stub, vectors)),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            count = await vectorize_project_from_graph("proj-1")

        assert count == 1
        # whole-project pass → full_sync: the stored hashes are listed (and stale points pruned)
        assert vectors.list_point_hashes.await_count > 0
        [point] = _upserted(vectors)
        assert point.fqn.value == "pkg.Svc"
        assert point.metadata["label"] == "Class"
        assert point.metadata["name"] == "Svc"
        assert point.metadata["signature"] == "class Svc"
        # NULL dropped — never embedded as text
        assert "description" not in point.metadata
        assert "description" not in point.text

    @pytest.mark.asyncio
    async def test_an_fqn_under_two_labels_is_embedded_once_under_the_first(self) -> None:
        """Two nodes of one fqn (ADR-197) arrive in one page; the pass keeps the one under the first
        label in sorted order, as the pass in label order kept it — the label is part of the point's id,
        so keeping the other would replace a stored point with a new one."""
        from analysis_worker.storage import vectorize_project_from_graph

        graph_stub = _label_routed_graph_stub({
            "Function": [{"fqn": "pkg.Twin", "name": "as a function"}],
            "Class": [{"fqn": "pkg.Twin", "name": "as a class"}],
        })
        vectors = _vector_service()

        with (
            patch("analysis_worker.storage.create_stub", side_effect=_routed(graph_stub, vectors)),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            count = await vectorize_project_from_graph("proj-1")

        assert count == 1
        [point] = _upserted(vectors)
        assert (point.metadata["label"], point.metadata["name"]) == ("Class", "as a class")

    @pytest.mark.asyncio
    async def test_paginates_past_a_full_page(self) -> None:
        """More rows than one page → the scan keysets through ALL of them.

        Pins the truncated-response fix: page size caps every gRPC response,
        and the cursor loop must not stop at the first page.
        """
        import analysis_worker.storage as storage_mod
        from analysis_worker.storage import vectorize_project_from_graph

        rows = [
            {"fqn": f"pkg.C{i:03d}", "name": f"C{i:03d}"}
            for i in range(5)
        ]
        graph_stub = _label_routed_graph_stub({"Class": rows})
        vectors = _vector_service()

        with (
            patch.object(storage_mod, "_VECTORIZE_PAGE_SIZE", 2),
            patch("analysis_worker.storage.create_stub", side_effect=_routed(graph_stub, vectors)),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            count = await vectorize_project_from_graph("proj-1")

        assert count == 5
        assert sorted(p.fqn.value for p in _upserted(vectors)) == [f"pkg.C{i:03d}" for i in range(5)]

    @pytest.mark.asyncio
    async def test_retries_truncated_page_on_fresh_channel(self) -> None:
        """A page that dies with grpclib's bare ``AssertionError`` ("Received
        less data than expected") is retried — and the retry opens a FRESH
        channel, never reusing the poisoned one."""
        from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
        from analysis_worker.storage import vectorize_project_from_graph

        good_stub = _label_routed_graph_stub({
            "Class": [{"fqn": "pkg.Svc", "name": "Svc"}],
        })
        broken_stub = AsyncMock()
        broken_stub.query = AsyncMock(
            side_effect=AssertionError("Received less data than expected"),
        )
        graph_sequence = [broken_stub]
        graph_channels: list[Any] = []
        vectors = _vector_service()

        def fake_create_stub(cls: type, *_args: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
            if cls is not GraphServiceStub:
                return vectors, MagicMock()
            graph_channels.append(cls)
            return (graph_sequence.pop(0) if graph_sequence else good_stub), MagicMock()

        with (
            patch("analysis_worker.storage.create_stub", side_effect=fake_create_stub),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            count = await vectorize_project_from_graph("proj-1")

        assert count == 1
        # First channel died mid-message; every page attempt built a new one.
        assert len(graph_channels) > 1

    @pytest.mark.asyncio
    async def test_scoped_pass_does_not_full_sync(self) -> None:
        from analysis_worker.storage import vectorize_project_from_graph

        graph_stub = _label_routed_graph_stub({
            "Class": [{"fqn": "pkg.Svc", "name": "Svc"}],
        })
        vectors = _vector_service()

        with (
            patch("analysis_worker.storage.create_stub", side_effect=_routed(graph_stub, vectors)),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            # only_fqns scopes the scan → must NOT prune the untouched majority.
            count = await vectorize_project_from_graph("proj-1", only_fqns={"pkg.Svc"})

        assert count == 1
        vectors.list_point_hashes.assert_not_called()
        vectors.delete_points.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_scope_short_circuits(self) -> None:
        from analysis_worker.storage import vectorize_project_from_graph

        with patch("analysis_worker.storage.create_stub") as create_stub:
            # An empty affected set is a no-op — never opens a channel to either service.
            count = await vectorize_project_from_graph("proj-1", only_fqns=set())

        assert count == 0
        create_stub.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_scan_that_fails_part_way_prunes_nothing(self) -> None:
        """Pruning reads "no node named this point" off the nodes the pass offered — a pass that stopped
        part way offered only some, and pruning on that would delete the points of the nodes it never
        reached. It deletes nothing and waits for the uploads it already started (ADR-219)."""
        import analysis_worker.storage as storage_mod
        from analysis_worker.storage import vectorize_project_from_graph

        rows = [{"fqn": f"pkg.C{i:03d}", "name": f"C{i:03d}"} for i in range(4)]
        good = _label_routed_graph_stub({"Class": rows})
        pages_served = 0

        async def query(request: Any, **_kw: Any) -> Any:  # noqa: ANN401
            nonlocal pages_served
            if request.parameters.get("after"):
                raise ValueError("graph-service refused the second page")
            pages_served += 1
            return await good.query(request)

        graph_stub = AsyncMock()
        graph_stub.query = AsyncMock(side_effect=query)
        vectors = _vector_service()
        vectors.list_point_hashes = AsyncMock(side_effect=lambda request, **_kw: hash_page(
            {str(uuid.UUID(int=7)): "a point the pass would have pruned"}
            if request.collection_name == CODE_ELEMENTS else {},
        ))

        with (
            patch.object(storage_mod, "_VECTORIZE_PAGE_SIZE", 2),
            patch.object(storage_mod, "VECTOR_BATCH_SIZE", 1),
            patch("analysis_worker.storage.create_stub", side_effect=_routed(graph_stub, vectors)),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
            pytest.raises(ValueError, match="second page"),
        ):
            await vectorize_project_from_graph("proj-1")

        assert pages_served >= 1, "the first page was served, so the pass had started uploading"
        assert [p.fqn.value for p in _upserted(vectors)] == ["pkg.C000", "pkg.C001"]
        vectors.delete_points.assert_not_called()

    def test_finding_excluded_from_graph_pass(self) -> None:
        # Findings are owned by the external-findings ingestion path; the merged-
        # graph pass must not scan/prune them (it would drop their source payload).
        from analysis_worker.storage import (
            GRAPH_VECTORIZED_LABELS,
            VECTORIZABLE_LABELS,
        )

        assert "Finding" in VECTORIZABLE_LABELS
        assert "Finding" not in GRAPH_VECTORIZED_LABELS
        assert VECTORIZABLE_LABELS - {"Finding"} == GRAPH_VECTORIZED_LABELS


# ---------------------------------------------------------------------------
# M6: write-time test-source marking
# ---------------------------------------------------------------------------


class TestNodeRowTestMarking:
    """Every node whose source lives under a test directory (or whose FQN
    points into test code) is marked ``is_test`` at write time — the single
    choke point that lets read queries exclude fixtures reliably, including
    namespace-based entities (C#/C++/PHP) that carry no path in the FQN."""

    def test_fixture_file_path_marks_is_test(self) -> None:
        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import node_row

        node = NodeData(
            fqn="p::csharp_class/Shop.Models.Book",
            label="Class",
            properties={"name": "Book", "file_path": "tests/reference/projects/csharp_shop/Book.cs"},
        )
        req = node_row(node, "p")
        assert req.properties["is_test"] == "true"

    def test_test_fqn_marks_is_test(self) -> None:
        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import node_row

        node = NodeData(
            fqn="p::python_package/tests.reference.projects.python_clean_arch.src.bookshop",
            label="PythonPackage",
            properties={"name": "bookshop", "path": "tests/reference/projects/python_clean_arch/src/bookshop"},
        )
        req = node_row(node, "p")
        assert req.properties["is_test"] == "true"

    def test_prod_node_not_marked(self) -> None:
        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import node_row

        node = NodeData(
            fqn="p::python_class/services.api.src.api_gateway.main.App",
            label="Class",
            properties={"name": "App", "file_path": "services/api/src/api_gateway/main.py"},
        )
        req = node_row(node, "p")
        assert "is_test" not in req.properties

    def test_explicit_plugin_marking_preserved(self) -> None:
        from ai_council_plugins.context import NodeData
        from analysis_worker.storage import node_row

        node = NodeData(
            fqn="p::pattern/observer:TestBriefingHandler",
            label="DetectedPattern",
            properties={"type": "observer", "is_test": True},
        )
        req = node_row(node, "p")
        assert req.properties["is_test"] == "true"


# ---------------------------------------------------------------------------
# M15: a layer's edge kinds are swept layer-scoped, of what this store did not write
# ---------------------------------------------------------------------------


class TestLayerEdgeSweep:
    @pytest.mark.asyncio
    async def test_layer_edges_refreshed(self, mock_graph_stub: MagicMock) -> None:
        """The layer's own edge kinds are swept of what this store did not write again, so removed
        imports/memberships do not linger — keyed on the source label and the writer the stamp names,
        so a shared edge name stays the layer's own."""
        live = json.dumps({"L2_dependencies:store-1": True})
        await _sweep_layer_edges(mock_graph_stub, "p", "L2_dependencies", live, LAYER_EDGE_SPECS)
        sweeps = [
            c.args[0] for c in mock_graph_stub.query.await_args_list
            if "DELETE r" in c.args[0].cypher
        ]
        assert any(":IMPORTS" in q.cypher for q in sweeps)
        assert any(":DEPENDS_ON" in q.cypher for q in sweeps)
        assert all("WHERE" in q.cypher for q in sweeps)
        assert all(LAYER_STORE_PROPERTY in q.cypher for q in sweeps)
        assert all(q.parameters.get("live_stamps") == live for q in sweeps)
        assert all(q.parameters.get("writer") == "L2_dependencies:" for q in sweeps)


class TestTheFullSyncPrunesEveryLabelThePassOwns:
    """A whole-project pass is the COMPLETE set of every label it vectorizes, so it prunes them all.

    The prune covered only the labels the run carried and skipped a collection it put nothing in.
    A label whose last node went — every ``:Endpoint`` of a project — therefore kept its points
    forever: measured 2026-09-30 on the stand, 8 ``architecture`` points of a project holding no
    Endpoint at all (ADR-191). The listing double answers the way vector-service does — only the
    points whose ``label`` is among those ASKED for — so a prune that asked for the wrong labels
    cannot find what it would delete.
    """

    @staticmethod
    def _stub(points: dict[str, list[tuple[str, str]]]) -> AsyncMock:
        """``points``: collection -> [(stored id, label)] for the project."""
        from ai_council_proto.ai_council.vector.v1 import (
            DeletePointsResponse,
            ListPointHashesResponse,
            UpsertResponse,
        )

        async def _listing(request: Any, **_kwargs: Any) -> ListPointHashesResponse:  # noqa: ANN401
            wanted = set(request.labels)
            return hash_page({
                point_id: "old"
                for point_id, label in points.get(request.collection_name, [])
                if not wanted or label in wanted
            })

        stub = AsyncMock()
        stub.upsert = AsyncMock(return_value=UpsertResponse())
        stub.delete_points = AsyncMock(return_value=DeletePointsResponse(deleted_count=0))
        stub.list_point_hashes = AsyncMock(side_effect=_listing)
        return stub

    @staticmethod
    def _pruned(stub: AsyncMock) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for call in stub.delete_points.call_args_list:
            request = call[0][0]
            out.setdefault(request.collection_name, []).extend(request.point_ids)
        return out

    @pytest.mark.asyncio
    async def test_a_label_with_no_node_left_is_pruned_in_a_collection_the_run_left_empty(
        self,
    ) -> None:
        import uuid

        from ai_council_plugins.context import NodeData
        from ai_council_shared.vector_collections import ARCHITECTURE, QUALITY
        from analysis_worker.storage import _store_vectors

        endpoint = str(uuid.UUID("e" * 32))
        smell = str(uuid.UUID("5" * 32))
        finding = str(uuid.UUID("f" * 32))
        stub = self._stub({
            ARCHITECTURE: [(endpoint, "Endpoint")],
            QUALITY: [(smell, "ArchSmell"), (finding, "Finding")],
        })
        # The run holds only code: no Endpoint and no smell is left in the project.
        node = NodeData(fqn="pkg.A", label="Class", properties={"name": "A"})
        with (
            patch("analysis_worker.storage.create_stub", return_value=(stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [node], full_sync=True)

        pruned = self._pruned(stub)
        assert pruned.get(ARCHITECTURE) == [endpoint]
        assert pruned.get(QUALITY) == [smell], (
            "a Finding belongs to the per-source ingestion path, which prunes it itself"
        )

    @pytest.mark.asyncio
    async def test_a_run_with_no_vectorizable_node_still_prunes_what_it_owns(self) -> None:
        import uuid

        from ai_council_shared.vector_collections import CODE_ELEMENTS as CODE
        from analysis_worker.storage import _store_vectors

        gone = str(uuid.UUID("a" * 32))
        stub = self._stub({CODE: [(gone, "Class")]})
        with (
            patch("analysis_worker.storage.create_stub", return_value=(stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [], full_sync=True)

        assert self._pruned(stub) == {CODE: [gone]}

    @pytest.mark.asyncio
    async def test_an_incremental_run_prunes_nothing(self) -> None:
        """The control: only a COMPLETE set may prune — a scoped run holds the changed subset."""
        import uuid

        from ai_council_shared.vector_collections import ARCHITECTURE
        from analysis_worker.storage import _store_vectors

        stub = self._stub({ARCHITECTURE: [(str(uuid.UUID("e" * 32)), "Endpoint")]})
        with (
            patch("analysis_worker.storage.create_stub", return_value=(stub, MagicMock())),
            patch("analysis_worker.storage.close_channel_safely", new=AsyncMock()),
        ):
            await _store_vectors("proj-1", [], full_sync=False)

        stub.list_point_hashes.assert_not_called()
        stub.delete_points.assert_not_called()
