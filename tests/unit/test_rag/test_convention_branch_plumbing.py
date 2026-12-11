"""The reader's branch survives every hop to graph-service (ADR-061 B5.3.c).

The chain is five hops — MCP tool → gateway client → api-gateway route →
rag-service → graph-service — and a field dropped at any one of them fails
silently: conventions still arrive, just not the ones bound to code that exists
only on the branch. Nothing errors, and the gap looks like "no rule applies".

This has already happened once in this work: a gateway response model omitted a
new field and ate it without a word.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from graph_service.domain.claim_delivery import briefing_payload
from rag_service.enforcement import ConventionCheckHandler
from rag_service.reader_line import ReaderLine

from tests.graph_query_doubles import query_reply
from tests.unit.test_rag.file_resolution import names_files


class _Graph:
    """Records the requests the enforcement service sends to graph-service."""

    def __init__(self) -> None:
        self.context_requests: list[Any] = []

    async def get_context_for_path(self, request: Any) -> Any:
        self.context_requests.append(request)
        return type("R", (), {"json_payload": "{}"})()

    async def get_project_conventions(self, request: Any) -> Any:
        return type("R", (), {"json_payload": "{}"})()


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> _Graph:
    stub = _Graph()
    monkeypatch.setattr(
        "rag_service.enforcement.GraphServiceStub", lambda _channel: stub,
    )
    monkeypatch.setattr(
        "rag_service.enforcement.create_stub",
        lambda stub_class, _address, **_kw: (stub_class(object()), object()),
    )

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(
        "rag_service.enforcement.close_channel_safely", _noop,
    )
    return stub


@pytest.mark.asyncio
class TestTheRagHop:
    async def test_the_branch_reaches_graph_service(self, graph: _Graph) -> None:
        await ConventionCheckHandler().check(
            project_id="p1", paths=["api/x.py"], line=ReaderLine(branch="feat/x"),
        )

        assert graph.context_requests
        assert graph.context_requests[0].branch == "feat/x"

    async def test_the_repository_reaches_it_too(self, graph: _Graph) -> None:
        """A branch name alone is not an identity when a project has several
        repositories, and both routinely call it ``main`` (ADR-046)."""
        await ConventionCheckHandler().check(
            project_id="p1", paths=["api/x.py"], line=ReaderLine(branch="main", repo_id="r1"),
        )

        assert graph.context_requests[0].repo_id == "r1"

    async def test_every_path_carries_it(self, graph: _Graph) -> None:
        """The paths are checked concurrently; threading the branch into only
        the first would be invisible in a single-file test."""
        await ConventionCheckHandler().check(
            project_id="p1",
            paths=["api/x.py", "api/y.py", "web/z.tsx"],
            line=ReaderLine(branch="feat/x"),
        )

        assert len(graph.context_requests) == 3
        assert all(r.branch == "feat/x" for r in graph.context_requests)

    async def test_no_branch_stays_empty(self, graph: _Graph) -> None:
        """The phase invariant: a caller that names no branch sends none, and
        graph-service serves it the base."""
        await ConventionCheckHandler().check(project_id="p1", paths=["api/x.py"])

        assert graph.context_requests[0].branch == ""
        assert graph.context_requests[0].repo_id == ""


class TestTheWireCarriesIt:
    def test_the_rag_request_has_the_fields(self) -> None:
        """A proto field that exists on neither side is the quietest way for a
        chain like this to lose a value."""
        from ai_council_proto.ai_council.rag.v1 import CheckConventionsRequest

        req = CheckConventionsRequest(
            project_id="p1", paths=["a"], branch="feat/x", repo_id="r1",
        )

        assert (req.branch, req.repo_id) == ("feat/x", "r1")

    def test_the_gateway_request_schema_accepts_them(self) -> None:
        from api_gateway.schemas.enforcement import CheckConventionsRequest

        # ``model_validate`` rather than the constructor: pyright synthesises
        # the __init__ without pydantic's defaults and demands every field.
        body = CheckConventionsRequest.model_validate({
            "project_id": "p1", "paths": ["a"], "branch": "feat/x", "repo": "r1",
        })

        assert (body.branch, body.repo) == ("feat/x", "r1")

    def test_the_gateway_schema_defaults_to_no_branch(self) -> None:
        from api_gateway.schemas.enforcement import CheckConventionsRequest

        body = CheckConventionsRequest.model_validate(
            {"project_id": "p1", "paths": ["a"]},
        )

        assert (body.branch, body.repo) == ("", "")


class _BriefGraph:
    """Records what the briefing asks graph-service for."""

    def __init__(self) -> None:
        self.knowledge_requests: list[Any] = []
        # The brief resolves its target first and returns early if nothing matches — without
        # this the knowledge fetch never runs and the test would pass for the wrong reason. A
        # path is resolved by ResolveFilePaths, answered here by graph-service's own handler.
        self.resolve_file_paths = names_files(("p1", "api/x.py"))

    async def get_knowledge_for_briefing(self, request: Any) -> Any:
        self.knowledge_requests.append(request)
        return type("R", (), {"json_payload": json.dumps(briefing_payload([], []))})()

    async def query(self, _request: Any) -> Any:
        return query_reply()

    async def get_entity_conventions(self, _request: Any) -> Any:
        return type("R", (), {"json_payload": "[]"})()

    async def get_project_conventions(self, _request: Any) -> Any:
        return type("R", (), {"json_payload": "[]"})()


@pytest.fixture
def brief_graph(monkeypatch: pytest.MonkeyPatch) -> _BriefGraph:
    stub = _BriefGraph()
    monkeypatch.setattr(
        "rag_service.enforcement.GraphServiceStub", lambda _channel: stub,
    )
    monkeypatch.setattr(
        "rag_service.enforcement.create_stub",
        lambda stub_class, _address, **_kw: (stub_class(object()), object()),
    )

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr("rag_service.enforcement.close_channel_safely", _noop)
    return stub


@pytest.mark.asyncio
class TestTheBriefingHop:
    """`brief_me_on` is the tool an agent calls first; a branch dropped here is
    the difference between seeing your own branch's knowledge and not."""

    async def _brief(self, handler: Any, **kw: Any) -> None:
        from rag_service.enforcement import BriefingHandler

        await BriefingHandler().brief(
            project_id="p1", target="api/x.py", **kw,
        )

    async def test_the_branch_reaches_the_knowledge_query(
        self, brief_graph: _BriefGraph,
    ) -> None:
        await self._brief(None, line=ReaderLine(branch="feat/x"))

        assert brief_graph.knowledge_requests
        assert brief_graph.knowledge_requests[0].branch == "feat/x"

    async def test_the_repository_reaches_it_too(
        self, brief_graph: _BriefGraph,
    ) -> None:
        await self._brief(None, line=ReaderLine(branch="main", repo_id="r1"))

        assert brief_graph.knowledge_requests[0].repo_id == "r1"

    async def test_no_branch_stays_empty(self, brief_graph: _BriefGraph) -> None:
        """The phase invariant: a caller that names no branch sends none."""
        await self._brief(None)

        assert brief_graph.knowledge_requests[0].branch == ""


class TestTheBriefWireCarriesIt:
    def test_the_rag_request_has_the_fields(self) -> None:
        from ai_council_proto.ai_council.rag.v1 import BriefMeOnRequest

        req = BriefMeOnRequest(
            project_id="p1", target="a", branch="feat/x", repo_id="r1",
        )

        assert (req.branch, req.repo_id) == ("feat/x", "r1")

    def test_the_gateway_schema_accepts_them(self) -> None:
        from api_gateway.schemas.enforcement import BriefMeOnRequest

        body = BriefMeOnRequest.model_validate({
            "project_id": "p1", "target": "a", "branch": "feat/x", "repo": "r1",
        })

        assert (body.branch, body.repo) == ("feat/x", "r1")

    def test_the_gateway_schema_defaults_to_no_branch(self) -> None:
        from api_gateway.schemas.enforcement import BriefMeOnRequest

        body = BriefMeOnRequest.model_validate({"project_id": "p1", "target": "a"})

        assert (body.branch, body.repo) == ("", "")
