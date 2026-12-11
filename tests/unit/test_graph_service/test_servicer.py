"""Unit tests for GraphServiceImpl (servicer)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    CreateEdgeRequest,
    DeleteProjectDataRequest,
    QueryRequest,
    UpsertNodeRequest,
)
from ai_council_shared.graph_batch import EdgeRow, NodeRow, batch_upsert_requests
from ai_council_shared.graph_query import query_rows
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


@pytest.fixture
def mock_repo() -> MagicMock:
    repo = MagicMock()
    repo.upsert_node = AsyncMock(return_value=None)
    repo.create_edge = AsyncMock(return_value=None)
    repo.batch_upsert = AsyncMock()
    # The generic `Query` now asks the planner what a query will touch before running
    # it (audit AF-240), so a repository standing in for the real one owes an `explain`.
    # It returns the plan Neo4j really produces for a labelled read — a benign shape,
    # copied rather than invented, so this fixture cannot vouch for a plan the database
    # would never emit.
    repo.explain = AsyncMock(return_value={
        "operatorType": "ProduceResults@neo4j",
        "args": {"Details": "`n.fqn`"},
        "children": [{"operatorType": "NodeByLabelScan@neo4j",
                      "args": {"Details": "n:Class"}, "children": []}],
    })
    repo.batch_create_edges = AsyncMock()
    repo.query = AsyncMock(return_value=[{"fqn": "a", "label": "Module"}])
    # A read now runs in a Neo4j READ transaction, where the database itself
    # refuses a write (audit AF-241), so a stand-in repository owes both paths.
    repo.query_readonly = AsyncMock(return_value=[{"fqn": "a", "label": "Module"}])
    repo.delete_project_data = AsyncMock(return_value=1)
    return repo


@pytest.fixture
def servicer(mock_repo: MagicMock) -> GraphServiceImpl:
    return GraphServiceImpl(repository=mock_repo)


class TestUpsertNode:
    @pytest.mark.asyncio
    async def test_upsert_calls_repo(self, servicer: GraphServiceImpl, mock_repo: MagicMock) -> None:
        req = UpsertNodeRequest(
            fqn=Fqn(value="project://mod.py"),
            label="Module",
            project_id="p1",
            properties={"loc": "42"},
        )
        resp = await servicer.upsert_node(req)
        assert resp is not None
        mock_repo.upsert_node.assert_called_once_with("Module", "project://mod.py", {"loc": "42", "project_id": "p1"})


class TestCreateEdge:
    @pytest.mark.asyncio
    async def test_create_edge_calls_repo(self, servicer: GraphServiceImpl, mock_repo: MagicMock) -> None:
        req = CreateEdgeRequest(
            source_fqn=Fqn(value="a"),
            target_fqn=Fqn(value="b"),
            edge_type="DEPENDS_ON",
            project_id="p1",
        )
        resp = await servicer.create_edge(req)
        assert resp is not None
        mock_repo.create_edge.assert_called_once()


class TestBatchUpsert:
    @pytest.mark.asyncio
    async def test_batch_processes_nodes_and_edges(self, servicer: GraphServiceImpl, mock_repo: MagicMock) -> None:
        requests = batch_upsert_requests(
            nodes=[
                NodeRow(fqn="a", label="Module", project_id="p1"),
                NodeRow(fqn="b", label="Module", project_id="p1"),
            ],
            edges=[EdgeRow(source_fqn="a", target_fqn="b", edge_type="IMPORTS")],
        )
        for request in requests:
            assert await servicer.batch_upsert(request) is not None
        # Servicer now uses UNWIND batch methods (not individual upsert_node)
        mock_repo.batch_upsert.assert_called_once_with(
            "Module",
            [
                {"fqn": "a", "properties": {"project_id": "p1"}},
                {"fqn": "b", "properties": {"project_id": "p1"}},
            ],
        )
        mock_repo.batch_create_edges.assert_called_once_with(
            "IMPORTS",
            [{"source_fqn": "a", "target_fqn": "b", "properties": {}}],
        )


class TestBatchUpsertFqnStripping:
    """Verify that 'fqn' is stripped from properties before Neo4j write."""

    @pytest.mark.asyncio
    async def test_fqn_removed_from_properties(
        self, servicer: GraphServiceImpl, mock_repo: MagicMock,
    ) -> None:
        """If a plugin includes 'fqn' in properties, it must be removed
        so that Neo4j MERGE SET n += properties does not overwrite the
        canonical FQN."""
        (request,) = batch_upsert_requests(nodes=[
            NodeRow(
                fqn="proj::php_file/App.Service",
                label="PHPFile",
                project_id="proj",
                properties={"fqn": "App\\Service", "name": "Service"},
            ),
        ])
        await servicer.batch_upsert(request)

        mock_repo.batch_upsert.assert_called_once()
        label, nodes = mock_repo.batch_upsert.call_args.args
        assert label == "PHPFile"
        assert len(nodes) == 1
        assert nodes[0]["fqn"] == "proj::php_file/App.Service"
        assert "fqn" not in nodes[0]["properties"]
        assert nodes[0]["properties"]["name"] == "Service"
        assert nodes[0]["properties"]["project_id"] == "proj"

    @pytest.mark.asyncio
    async def test_properties_without_fqn_unchanged(
        self, servicer: GraphServiceImpl, mock_repo: MagicMock,
    ) -> None:
        """Properties that don't contain 'fqn' pass through normally."""
        (request,) = batch_upsert_requests(nodes=[
            NodeRow(
                fqn="proj::directory/src", label="Directory", project_id="proj",
                properties={"name": "src"},
            ),
        ])
        await servicer.batch_upsert(request)

        _, nodes = mock_repo.batch_upsert.call_args.args
        assert nodes[0]["properties"] == {"name": "src", "project_id": "proj"}


class TestParseQueryParams:
    """Tests for _parse_query_params — gRPC string params to native types for Neo4j."""

    def test_parses_json_array(self) -> None:
        from graph_service.query_guard import _parse_query_params
        result = _parse_query_params({"fqns": '["a","b","c"]'})
        assert result["fqns"] == ["a", "b", "c"]

    def test_parses_json_object(self) -> None:
        from graph_service.query_guard import _parse_query_params
        result = _parse_query_params({"data": '{"key":"val"}'})
        assert result["data"] == {"key": "val"}

    def test_preserves_plain_strings(self) -> None:
        from graph_service.query_guard import _parse_query_params
        result = _parse_query_params({"name": "simple", "id": "proj-123"})
        assert result["name"] == "simple"
        assert result["id"] == "proj-123"

    def test_preserves_invalid_json_starting_with_bracket(self) -> None:
        from graph_service.query_guard import _parse_query_params
        result = _parse_query_params({"val": "[not valid json"})
        assert result["val"] == "[not valid json"

    def test_empty_string(self) -> None:
        from graph_service.query_guard import _parse_query_params
        result = _parse_query_params({"empty": ""})
        assert result["empty"] == ""

    def test_mixed_params(self) -> None:
        from graph_service.query_guard import _parse_query_params
        result = _parse_query_params({
            "project_id": "p1",
            "fqns": '["fqn1","fqn2"]',
            "limit": "10",
        })
        assert result["project_id"] == "p1"
        assert result["fqns"] == ["fqn1", "fqn2"]
        assert result["limit"] == "10"


class TestQuery:
    @pytest.mark.asyncio
    async def test_query_returns_rows(self, servicer: GraphServiceImpl) -> None:
        req = QueryRequest(
            cypher="MATCH (n:Class {project_id: $pid}) RETURN n.fqn",
            project_id="p1", parameters={"pid": "p1"},
        )
        resp = await servicer.query(req)
        assert len(query_rows(resp)) == 1
        assert len(resp.columns) > 0

    @pytest.mark.asyncio
    async def test_query_parses_json_array_parameter(
        self, servicer: GraphServiceImpl, mock_repo: MagicMock,
    ) -> None:
        """Verify UNWIND $fqns receives a list, not a JSON string."""
        req = QueryRequest(
            cypher="UNWIND $fqns AS fqn MATCH (n {fqn: fqn, project_id: $pid}) RETURN n",
            project_id="p1",
            parameters={"fqns": '["fqn1","fqn2"]', "pid": "p1"},
        )
        await servicer.query(req)
        # A read goes to the read-only path, and gets a native list, not a string
        params = mock_repo.query_readonly.call_args[0][1]
        assert params["fqns"] == ["fqn1", "fqn2"]

    @pytest.mark.asyncio
    async def test_query_preserves_plain_string_parameters(
        self, servicer: GraphServiceImpl, mock_repo: MagicMock,
    ) -> None:
        req = QueryRequest(
            cypher="MATCH (n:Class {project_id: $pid}) RETURN n",
            project_id="project-123",
            parameters={"pid": "project-123"},
        )
        await servicer.query(req)
        params = mock_repo.query_readonly.call_args[0][1]
        assert params["pid"] == "project-123"


class TestDeleteProjectData:
    @pytest.mark.asyncio
    async def test_delete_calls_repo(self, servicer: GraphServiceImpl, mock_repo: MagicMock) -> None:
        req = DeleteProjectDataRequest(project_id="p1::overlay/task/t1")
        resp = await servicer.delete_project_data(req)
        assert resp is not None
        mock_repo.delete_project_data.assert_called_once_with("p1::overlay/task/t1")

    @pytest.mark.asyncio
    async def test_a_refused_scope_is_the_callers_to_fix(
        self, servicer: GraphServiceImpl, mock_repo: MagicMock,
    ) -> None:
        # The repository refuses a project's base id (ADR-180); the caller must hear it as its
        # own mistake, with the reason, not as a server fault.
        mock_repo.delete_project_data.side_effect = ValueError("'p1' is a project's base id")
        with pytest.raises(GRPCError) as exc:
            await servicer.delete_project_data(DeleteProjectDataRequest(project_id="p1"))
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT
        assert "base id" in str(exc.value.message)
