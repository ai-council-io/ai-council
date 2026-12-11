"""What the purge RPCs promise on the wire (ADR-180), driven through the real servicer and domain.

The Cypher itself is proven on a real Neo4j (`tests/integration/test_project_purge_neo4j.py`).
Here the store is a double that answers each phase by its sentinel line, so what is under test
is the part a database cannot see: which phases run in which order, what the caller is refused,
and that every number the domain computed reaches the response.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DescribeProjectScopeRequest,
    ListProjectScopesRequest,
    PurgeProjectDataBatchRequest,
    PurgeScope,
)
from ai_council_shared.overlays import branch_overlay_id
from graph_service.domain import project_purge
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

PID = "11111111-1111-1111-1111-111111111111"
BRANCH = branch_overlay_id(PID, "repo-1", "main")


class _Store:
    """Answers each statement by its `// project-purge:<phase>` line, and records the order."""

    def __init__(self, deleted: dict[str, list[int]], **reads: list[dict[str, Any]]) -> None:
        self._deleted = {phase: list(counts) for phase, counts in deleted.items()}
        self._reads = reads
        self.asked: list[tuple[str, dict[str, Any]]] = []

    @staticmethod
    def _phase(cypher: str) -> str:
        for line in cypher.splitlines():
            if line.strip().startswith("// project-purge:"):
                return line.strip().removeprefix("// project-purge:")
        raise AssertionError(f"a statement without its sentinel: {cypher!r}")

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        phase = self._phase(cypher)
        self.asked.append((phase, params))
        counts = self._deleted.get(phase) or [0]
        count = counts.pop(0) if len(counts) > 1 else counts[0]
        return [{"labelled": count} if phase == "unlabelled" else {"deleted": count}]

    async def query_readonly(self, cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        phase = self._phase(cypher)
        self.asked.append((phase, params))
        return self._reads.get(phase.replace("-", "_"), [])


def _servicer(store: _Store) -> GraphServiceImpl:
    return GraphServiceImpl(repository=store)  # type: ignore[arg-type]


async def _batch(store: _Store, **kwargs: Any) -> Any:  # noqa: ANN401
    request = PurgeProjectDataBatchRequest(**{"project_id": PID, "scope": PurgeScope.ALL, **kwargs})
    return await _servicer(store).purge_project_data_batch(request)


class TestPhases:
    async def test_the_first_phase_with_anything_answers(self) -> None:
        store = _Store({"base": [0], "overlays": [7], "unlabelled": [3]})
        resp = await _batch(store)
        assert (resp.deleted_count, resp.phase, resp.done) == (7, "overlays", False)
        assert [phase for phase, _ in store.asked] == [
            "base-edges", "base", "overlays-edges", "overlays",
        ]

    async def test_done_only_when_every_phase_found_nothing(self) -> None:
        store = _Store({})
        resp = await _batch(store)
        assert (resp.deleted_count, resp.phase, resp.done) == (0, "", True)
        assert [phase for phase, _ in store.asked] == [
            "base-edges", "base", "overlays-edges", "overlays", "unlabelled",
        ]

    async def test_labelling_stragglers_is_not_done(self) -> None:
        # Nodes outside the index were given `:Entity`; the next call's indexed phases take
        # this project's. Calling that "done" would leave them behind.
        store = _Store({"unlabelled": [3]})
        resp = await _batch(store)
        assert (resp.deleted_count, resp.phase, resp.done) == (0, "unlabelled", False)

    async def test_the_prefix_carries_the_separator(self) -> None:
        store = _Store({})
        await _batch(store)
        prefixes = {params["overlay_prefix"] for _, params in store.asked if "overlay_prefix" in params}
        assert prefixes == {f"{PID}::overlay/"}

    async def test_an_overlay_has_no_overlay_phase_and_no_store_wide_labelling(self) -> None:
        store = _Store({})
        await _batch(store, project_id=BRANCH)
        assert [phase for phase, _ in store.asked] == ["base-edges", "base"]
        assert store.asked[0][1]["overlay_prefix"] is None

    @pytest.mark.parametrize(
        ("requested", "sent"),
        [(0, project_purge.DEFAULT_BATCH_SIZE), (250, 250), (10**9, project_purge.MAX_BATCH_SIZE)],
    )
    async def test_the_batch_size_is_bounded(self, requested: int, sent: int) -> None:
        store = _Store({"base": [1]})
        await _batch(store, batch_size=requested)
        assert dict(store.asked)["base"]["batch_size"] == sent


class TestEdgesGoFirst:
    """A node batch deletes the nodes' relationships with them, and a transaction pays for
    each relationship (~1 KB on Neo4j 5.26): a hub in a node-bounded batch overran the
    transaction's memory (knowledge/note/b62a83cd01c5484fa764b231530cd98a). Edges are taken
    first, in batches of their own size, and reported as edges — not as nodes."""

    @pytest.mark.parametrize(
        ("phase", "kwargs"),
        [
            ("base-edges", {}),
            ("overlays-edges", {}),
            ("analysis-edges", {"scope": PurgeScope.ANALYSIS}),
        ],
    )
    async def test_an_edge_batch_answers_before_any_node_is_taken(
        self, phase: str, kwargs: dict[str, Any],
    ) -> None:
        node_phase = phase.removesuffix("-edges")
        store = _Store({phase: [20_000], node_phase: [9]})
        resp = await _batch(store, **kwargs)
        assert (resp.deleted_count, resp.edges_deleted_count, resp.phase, resp.done) == (
            0, 20_000, phase, False,
        )
        assert node_phase not in [asked for asked, _ in store.asked]

    async def test_a_node_batch_reports_no_edges(self) -> None:
        resp = await _batch(_Store({"base": [5_000]}))
        assert (resp.deleted_count, resp.edges_deleted_count, resp.phase) == (5_000, 0, "base")

    async def test_the_edge_batch_has_its_own_bound_whatever_the_caller_asks(self) -> None:
        store = _Store({"base": [1]})
        await _batch(store, batch_size=project_purge.MAX_BATCH_SIZE)
        assert dict(store.asked)["base-edges"]["edge_batch_size"] == project_purge.EDGE_BATCH_SIZE


class TestAClear:
    async def test_it_reports_what_it_kept_when_done(self) -> None:
        store = _Store({}, kept=[{"kept": 2_700, "kept_authored": 2_693}])
        resp = await _batch(store, scope=PurgeScope.ANALYSIS)
        assert resp.done
        assert (resp.kept_count, resp.kept_authored_count) == (2_700, 2_693)
        assert [phase for phase, _ in store.asked] == ["analysis-edges", "analysis", "kept"]

    async def test_a_batch_that_deleted_is_not_done_and_counts_nothing_kept(self) -> None:
        store = _Store({"analysis": [5_000]}, kept=[{"kept": 1, "kept_authored": 1}])
        resp = await _batch(store, scope=PurgeScope.ANALYSIS)
        assert (resp.deleted_count, resp.phase, resp.done) == (5_000, "analysis", False)
        assert (resp.kept_count, resp.kept_authored_count) == (0, 0)


class TestRefusals:
    """Each is the caller's mistake, named — never a server fault, never a guess."""

    @pytest.mark.parametrize(
        ("kwargs", "reason"),
        [
            ({"scope": PurgeScope.UNSPECIFIED}, "scope"),
            ({"project_id": ""}, "empty"),
            ({"project_id": BRANCH, "scope": PurgeScope.ANALYSIS}, "overlay"),
            ({"batch_size": -1}, "negative"),
        ],
    )
    async def test_it_is_refused_before_anything_is_deleted(
        self, kwargs: dict[str, Any], reason: str,
    ) -> None:
        store = _Store({"base": [9], "analysis": [9]})
        with pytest.raises(GRPCError) as exc:
            await _batch(store, **kwargs)
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT
        assert reason in str(exc.value.message)
        assert store.asked == []


class TestScopes:
    async def test_overlays_are_counted_under_their_project(self) -> None:
        store = _Store({}, list_scopes=[
            {"project_id": PID, "nodes": 10}, {"project_id": "p2", "nodes": 90},
            {"project_id": PID, "nodes": 5},
        ])
        resp = await _servicer(store).list_project_scopes(ListProjectScopesRequest())
        assert [(s.project_id, s.nodes) for s in resp.scopes] == [("p2", 90), (PID, 15)]

    async def test_a_description_carries_every_number_the_domain_computed(self) -> None:
        store = _Store(
            {},
            describe_base=[
                {"kind": "Class", "nodes": 4, "analysis_nodes": 4, "authored_nodes": 0,
                 "last_write": "2026-09-27T10:00:00"},
                {"kind": "KnowledgeEntry", "nodes": 1, "analysis_nodes": 0, "authored_nodes": 1,
                 "last_write": "2026-09-28T09:00:00"},
            ],
            describe_overlays=[
                {"kind": "Class", "nodes": 3, "analysis_nodes": 3, "authored_nodes": 0,
                 "last_write": ""},
            ],
        )
        resp = await _servicer(store).describe_project_scope(
            DescribeProjectScopeRequest(project_id=PID),
        )
        assert (resp.nodes, resp.overlay_nodes, resp.analysis_nodes, resp.authored_nodes) == (
            8, 3, 7, 1,
        )
        assert resp.last_write == "2026-09-28T09:00:00"
        assert resp.nodes_by_kind == {"Class": 7, "KnowledgeEntry": 1}

    async def test_an_overlay_is_not_described(self) -> None:
        with pytest.raises(GRPCError) as exc:
            await _servicer(_Store({})).describe_project_scope(
                DescribeProjectScopeRequest(project_id=BRANCH),
            )
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT
