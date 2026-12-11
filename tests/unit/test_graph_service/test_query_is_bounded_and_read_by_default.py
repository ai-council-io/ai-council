"""`Query` is bounded to a project, and it reads unless told otherwise.

Two audit items, one mechanism, because they are the same question asked about
different axes: WHAT may this query reach, and WHAT may it do to it.

* **AF-242** — the removed `Traverse` RPC had no project filter at all: `MATCH
  (start:Entity {fqn: $fqn})` went to whichever project Neo4j reached first.
  Nothing stopped the next query repeating it. So the server now refuses a query
  that does not bind its project id into the parameters.
* **AF-241** — anyone holding a channel could send `DETACH DELETE`. These
  channels carry no caller identity (no mTLS, no metadata, no interceptor), so
  the restriction cannot be an authorisation rule. Instead reading is the
  default and Neo4j enforces it: `repository.query_readonly` runs the statement
  in a READ transaction, where the DATABASE refuses any write.

Why the enforcement is not a list of destructive clauses: such a list is a text
instrument over a language that grows, and it is wrong the day Cypher adds a
clause. Measured against the live Neo4j 5.26.29 rather than assumed — a write in
READ mode returns `Neo.ClientError.Statement.AccessMode` and writes nothing on
the way to the refusal.

## What the project check does NOT promise

It is a NECESSARY condition. A query may bind `$pid` and then never mention it
in a `WHERE`, and nothing here notices. It catches the shape that has actually
occurred: a query with no project parameter to bind at all.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest
from graph_service.query_guard import _project_is_bound
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

_PROJECT = "proj-1"
_READ_PLAN: dict[str, Any] = {
    "operatorType": "ProduceResults@neo4j",
    "args": {},
    "children": [{
        "operatorType": "NodeByLabelScan@neo4j",
        "args": {"Details": "n:Class"},
        "children": [],
    }],
}


@pytest.fixture
def repo() -> MagicMock:
    stand_in = MagicMock()
    stand_in.explain = AsyncMock(return_value=_READ_PLAN)
    stand_in.query = AsyncMock(return_value=[])
    stand_in.query_readonly = AsyncMock(return_value=[])
    return stand_in


@pytest.fixture
def servicer(repo: MagicMock) -> GraphServiceImpl:
    return GraphServiceImpl(repository=repo)


def _request(**over: Any) -> QueryRequest:
    base: dict[str, Any] = {
        "cypher": "MATCH (n:Class {project_id: $pid}) RETURN n.fqn",
        "parameters": {"pid": _PROJECT},
        "project_id": _PROJECT,
    }
    base.update(over)
    return QueryRequest(**base)


class TestTheProjectBoundary:
    async def test_a_query_without_a_project_is_refused(self, servicer: GraphServiceImpl) -> None:
        """Its own refusal, not the binding one.

        The first version of this test asserted only that the message mentioned
        `project_id` — which the BINDING refusal also does, so deleting this
        check left the test green. The two guards are distinguished here by what
        each one says.
        """
        with pytest.raises(GRPCError) as caught:
            await servicer.query(_request(project_id=""))
        assert caught.value.status is GRPCStatus.INVALID_ARGUMENT
        assert "is required" in str(caught.value.message)

    async def test_an_empty_project_is_not_rescued_by_an_empty_parameter(
        self, servicer: GraphServiceImpl, repo: MagicMock,
    ) -> None:
        """Why the emptiness check is not redundant with the binding check.

        `_project_is_bound("", {"pid": ""})` is TRUE — an empty string equals an
        empty string — so a query carrying no project at all would pass the
        binding test and reach Neo4j unbounded. That is the exact shape AF-242
        is about, arrived at from the other side.
        """
        with pytest.raises(GRPCError) as caught:
            await servicer.query(_request(project_id="", parameters={"pid": ""}))
        assert "is required" in str(caught.value.message)
        repo.query_readonly.assert_not_awaited()

    async def test_a_project_that_reaches_no_parameter_is_refused(
        self, servicer: GraphServiceImpl,
    ) -> None:
        """The `Traverse` shape: an fqn and nothing else."""
        with pytest.raises(GRPCError) as caught:
            await servicer.query(_request(
                cypher="MATCH (start:Entity {fqn: $fqn}) RETURN start.fqn",
                parameters={"fqn": "some/entity"},
            ))
        assert caught.value.status is GRPCStatus.INVALID_ARGUMENT
        assert "not bound" in str(caught.value.message)

    async def test_the_refusal_happens_before_neo4j_is_touched(
        self, servicer: GraphServiceImpl, repo: MagicMock,
    ) -> None:
        with pytest.raises(GRPCError):
            await servicer.query(_request(parameters={"fqn": "x"}))
        repo.explain.assert_not_awaited()
        repo.query.assert_not_awaited()
        repo.query_readonly.assert_not_awaited()


class TestTheProjectPredicateItself:
    """Every shape the predicate must judge, including the ones it once got wrong.

    The first version named `list`, `tuple` and `dict.values()` by type, and a
    peer executing it — rather than reading it — found three FALSE NEGATIVES: a
    dict KEY, a set, and bytes. The direction matters: a false negative refuses a
    correctly scoped query, and whoever believes the refusal rewrites working
    code. The predicate now walks by protocol (`Mapping`, `Iterable`) so the next
    container type is covered before it arrives.
    """

    @pytest.mark.parametrize(
        ("params", "bound"),
        [
            ({"pid": _PROJECT}, True),
            ({"pids": [_PROJECT]}, True),
            # An overlay IS the project, scoped: `overlay_project_id` builds
            # `{project_id}::overlay/{task}`, and branch-aware readers pass a list
            # of those. Requiring equality would refuse correct queries.
            ({"pids": [f"{_PROJECT}::overlay/task-9"]}, True),
            ({"nested": {"scope": _PROJECT}}, True),
            # A KEY scopes as well as a value, and this one is REACHABLE: a JSON
            # object parameter arrives here as a dict whose keys are its object
            # keys, so `{"proj-1": [...]}` is a real shape, not a hypothetical.
            ({"nested": {_PROJECT: ["x"]}}, True),
            ({"p": (_PROJECT,)}, True),
            # Unreachable through `_parse_query_params` — JSON has neither literal
            # — and covered anyway, because a predicate should be right about its
            # own domain rather than about the encoder that feeds it today.
            ({"pids": {_PROJECT}}, True),
            ({"pid": _PROJECT.encode()}, True),
            ({"fqn": "some/entity"}, False),
            ({"pid": "another-project"}, False),
            # A project id that merely CONTAINS this one is a different project.
            ({"pid": f"not-{_PROJECT}"}, False),
            # …and one that STARTS with it but is not scoped by it: the separator
            # is what makes an overlay an overlay.
            ({"pid": f"{_PROJECT}x"}, False),
            ({}, False),
        ],
    )
    def test_the_shapes_that_count_as_bound(
        self, params: dict[str, Any], bound: bool,
    ) -> None:
        assert _project_is_bound(_PROJECT, params) is bound


class TestTheAccessMode:
    async def test_a_query_reads_unless_it_says_otherwise(
        self, servicer: GraphServiceImpl, repo: MagicMock,
    ) -> None:
        await servicer.query(_request())
        repo.query_readonly.assert_awaited_once()
        repo.query.assert_not_awaited()

    async def test_a_declared_write_gets_a_write_transaction(
        self, servicer: GraphServiceImpl, repo: MagicMock,
    ) -> None:
        await servicer.query(_request(write=True))
        repo.query.assert_awaited_once()
        repo.query_readonly.assert_not_awaited()

    async def test_the_read_path_passes_parameters_without_name_collisions(
        self, servicer: GraphServiceImpl, repo: MagicMock,
    ) -> None:
        """`query_readonly` takes a dict, not `**kwargs`.

        A Cypher parameter may be called anything — `cypher`, `params`, `self` —
        and splatting them into a signature makes such a name a TypeError at run
        time rather than a parameter.
        """
        await servicer.query(_request(parameters={"pid": _PROJECT, "cypher": "x"}))
        _name, args, _kwargs = repo.query_readonly.mock_calls[0]
        assert args[1] == {"pid": _PROJECT, "cypher": "x"}
