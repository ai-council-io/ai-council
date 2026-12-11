"""A knowledge entry found by the vector index reaches only a reader allowed to see it (ADR-126).

Qdrant holds a point for every entry and filters by `project_id` alone. Measured 2026-09-22:
`ask_question` answered with another user's private draft, body included; `find_similar` printed a
draft's title and first 200 characters; the gateway's search routes handed such rows to the UI and
to agents. `test_every_knowledge_vector_read_asks_who_may_see.py` proves every reader ASKS; this
file proves the answer is USED — layer by layer, each against a double of the next layer that can
say "hidden", plus the failure that must withhold rather than pass rows unchecked.

ADR-233 BR-4.5: an entry's revision written on another line has a point of its own, carrying the revision's
address (`REVISION_FIELD`) beside the entry's fqn. The answer names the text each reader gets, and a point
that is not that text — the branch's revision, found by a query close to ITS words — reaches no reader.

BR-4.5b: the question carries the reader's LINE, and graph-service answers on it — each hop below hands the line the
caller stated to the next, and the gateway's mention check reads the body of that line's text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import GetKnowledgeBatchRequest
from ai_council_shared.knowledge_visibility import (
    NO_LINE,
    REVISION_FIELD,
    ReaderLine,
    admitted,
    visible_knowledge_fqns,
)
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

PID = "p1"
SHOWN = f"{PID}::knowledge/decision/shown"
HIDDEN = f"{PID}::knowledge/note/someone-elses-draft"
CODE = f"{PID}::python_class/app.Repository"
#: A revision of SHOWN written on another line; its point carries the entry's fqn and this address.
BRANCH_TEXT = f"{SHOWN}@1"


@dataclass
class _Payload:
    json_payload: str


class _Graph:
    """graph-service as the reader sees it: knows which entries are visible, or is down."""

    def __init__(
        self, visible: set[str] | None = None, *, down: bool = False, texts: dict[str, str] | None = None,
    ) -> None:
        self.visible = visible if visible is not None else {SHOWN}
        self.down = down
        #: The text each visible entry is read by, when not its own (the head): a revision's address.
        self.texts = texts or {}
        self.asked: list[GetKnowledgeBatchRequest] = []
        self.resolve_entity_files = AsyncMock(return_value=_Payload('{"files": {}}'))

    async def get_knowledge_batch(self, request: GetKnowledgeBatchRequest, /, **_: Any) -> _Payload:  # noqa: ANN401
        self.asked.append(request)
        if self.down:
            msg = "graph-service unreachable"
            raise ConnectionError(msg)
        return _Payload(json.dumps({
            "entries": [{"fqn": f, "revision": self.texts.get(f, "")} for f in request.fqns if f in self.visible],
        }))


# ---------------------------------------------------------------------------------------------
# The shared question
# ---------------------------------------------------------------------------------------------


class TestTheQuestion:
    async def test_it_asks_for_fqns_only_in_canonical_form_as_the_caller(self) -> None:
        graph = _Graph()
        visible = await visible_knowledge_fqns(
            graph, PID, ["knowledge/decision/shown", HIDDEN], caller_user_id="u-1", line=NO_LINE,
        )
        assert dict(visible) == {SHOWN: ""}, "the head's text is named by the empty address"
        [asked] = graph.asked
        assert asked.fqns_only is True, "bodies are not wanted — one entry weighs 392 KB"
        assert set(asked.fqns) == {SHOWN, HIDDEN}
        assert asked.caller_user_id == "u-1"
        assert (asked.branch, asked.repo_id, asked.task_id, asked.base) == ("", "", "", ""), "no line stated"

    async def test_the_reader_s_line_goes_out_with_the_question(self) -> None:
        graph = _Graph()
        await visible_knowledge_fqns(graph, PID, [SHOWN], line=ReaderLine("feat/x", "r-1", "t-1", "b" * 40))
        [asked] = graph.asked
        assert (asked.branch, asked.repo_id, asked.task_id, asked.base) == ("feat/x", "r-1", "t-1", "b" * 40)

    async def test_it_raises_rather_than_answering_when_it_cannot_ask(self) -> None:
        with pytest.raises(ConnectionError):
            await visible_knowledge_fqns(_Graph(down=True), PID, [SHOWN], line=NO_LINE)

    def test_admitted_passes_code_and_visible_knowledge_only(self) -> None:
        visible = {SHOWN: ""}
        assert admitted(PID, CODE, visible, revision="")
        assert admitted(PID, SHOWN, visible, revision="")
        assert admitted(PID, "knowledge/decision/shown", visible, revision=""), "the short form is the same entry"
        assert not admitted(PID, HIDDEN, visible, revision="")

    def test_a_point_passes_only_when_it_is_the_text_the_reader_gets(self) -> None:
        """BR-4.5: the branch's revision is not handed to a reader who gets the head, and the head is not handed to a
        reader who gets the revision — neither its body, nor its title, nor its rank."""
        assert not admitted(PID, SHOWN, {SHOWN: ""}, revision=BRANCH_TEXT)
        assert admitted(PID, SHOWN, {SHOWN: BRANCH_TEXT}, revision=BRANCH_TEXT)
        assert not admitted(PID, SHOWN, {SHOWN: BRANCH_TEXT}, revision="")

    async def test_the_answer_names_the_text_each_entry_is_read_by(self) -> None:
        visible = await visible_knowledge_fqns(_Graph(texts={SHOWN: BRANCH_TEXT}), PID, [SHOWN], line=NO_LINE)
        assert dict(visible) == {SHOWN: BRANCH_TEXT}

    async def test_an_answer_naming_no_text_admits_no_revision(self) -> None:
        """A graph-service from before revisions answers fqns alone: that reads as the head's text, so a revision's
        point is then admitted to nobody — the error falls on the hiding side."""

        class _Before(_Graph):
            async def get_knowledge_batch(self, request: GetKnowledgeBatchRequest, /, **_: Any) -> _Payload:  # noqa: ANN401
                return _Payload(json.dumps({"entries": [{"fqn": f} for f in request.fqns if f in self.visible]}))

        visible = await visible_knowledge_fqns(_Before(), PID, [SHOWN], line=NO_LINE)
        assert not admitted(PID, SHOWN, visible, revision=BRANCH_TEXT)
        assert admitted(PID, SHOWN, visible, revision="")


# ---------------------------------------------------------------------------------------------
# graph-service: the same predicate, without the bodies
# ---------------------------------------------------------------------------------------------


class TestTheLightProjection:
    async def test_fqns_only_asks_the_delivery_predicate_and_returns_fqns(self) -> None:
        from graph_service.domain.knowledge import queries as knowledge_queries
        from graph_service.domain.knowledge import reads as knowledge_reads
        from graph_service.domain.knowledge import revision_select

        repo = MagicMock()
        repo.query = AsyncMock(return_value=[{"fqn": SHOWN, "revision": BRANCH_TEXT}])
        result = await knowledge_reads.visible_texts(repo, PID, [SHOWN, HIDDEN], "u-1", line=None)
        assert result == {"entries": [{"fqn": SHOWN, "revision": BRANCH_TEXT}]}
        cypher = repo.query.await_args.args[0]
        assert cypher == knowledge_reads._visible_texts_cypher(knowledge_reads._UNSCOPED_BATCH)  # noqa: SLF001
        assert knowledge_queries._DELIVERY_FILTER in cypher  # noqa: SLF001
        # The text is the one choice every reader makes (BR-D6), and only its address is projected: for an entry
        # without revisions that reads no property of the head, and the bodies (392 KB for one entry) stay unread.
        assert f"WITH k, {revision_select.chosen('revision')} AS revision" in cypher
        assert "text.content" not in cypher
        assert repo.query.await_args.kwargs["uid"] == "u-1"
        assert "scope_kind" in repo.query.await_args.kwargs, "the choice needs the reader's scope parameters"


# ---------------------------------------------------------------------------------------------
# rag-service: find_similar and ask_question
# ---------------------------------------------------------------------------------------------


@dataclass
class _VFqn:
    value: str


@dataclass
class _VHit:
    fqn: _VFqn
    text: str = "title | note | body text"
    score: float = 0.9
    metadata: dict[str, str] = field(default_factory=lambda: {"title": "t", "type": "note"})


def _branch_hit() -> _VHit:
    """The point of SHOWN's revision on another line — the closest hit, and its text is not the reader's."""
    return _VHit(
        _VFqn(SHOWN), text="the branch's words", score=0.99,
        metadata={"title": "the branch's title", "type": "note", REVISION_FIELD: BRANCH_TEXT},
    )


class TestFindSimilar:
    async def _search(self, graph: _Graph) -> Any:  # noqa: ANN401
        from rag_service.enforcement import SimilarityHandler

        vector = MagicMock()
        vector.search = AsyncMock(
            return_value=MagicMock(results=[_VHit(_VFqn(SHOWN)), _VHit(_VFqn(HIDDEN)), _branch_hit()]),
        )
        handler = SimilarityHandler.__new__(SimilarityHandler)
        return await handler._search_knowledge(vector, graph, PID, "query", 5, line=NO_LINE)  # type: ignore[arg-type]  # noqa: SLF001

    async def test_a_hidden_entry_is_not_printed(self) -> None:
        fetched = await self._search(_Graph())
        assert [row["fqn"] for row in fetched.entries] == [SHOWN]
        assert [row["title"] for row in fetched.entries] == ["t"], "the branch's revision was printed"

    async def test_the_revision_the_reader_gets_is_printed_and_the_head_is_not(self) -> None:
        fetched = await self._search(_Graph(texts={SHOWN: BRANCH_TEXT}))
        assert [row["title"] for row in fetched.entries] == ["the branch's title"]

    async def test_an_unanswerable_question_withholds_and_says_so(self) -> None:
        fetched = await self._search(_Graph(down=True))
        assert not fetched.entries
        assert fetched.degraded is not None


class TestAskQuestion:
    @staticmethod
    def _row(fqn: str, collection: str, revision: str = "") -> dict[str, Any]:
        payload = {"fqn": fqn, "text": "body", **({REVISION_FIELD: revision} if revision else {})}
        return {"id": revision or fqn, "score": 0.9, "collection": collection, "payload": payload}

    async def _keep(
        self, monkeypatch: pytest.MonkeyPatch, graph: _Graph,
    ) -> tuple[Any, Any, list[Any]]:
        from rag_service import grpc_server

        monkeypatch.setattr(grpc_server, "create_stub", lambda *_a, **_k: (graph, object()))
        monkeypatch.setattr(grpc_server, "close_channel_safely", AsyncMock())
        streams = [[
            self._row(CODE, CODE_ELEMENTS),
            self._row(SHOWN, KNOWLEDGE_COLLECTION),
            self._row(HIDDEN, KNOWLEDGE_COLLECTION),
            self._row(SHOWN, KNOWLEDGE_COLLECTION, revision=BRANCH_TEXT),
        ]]
        refused = [(0.58, HIDDEN, 0.62, ""), (0.57, SHOWN, 0.62, BRANCH_TEXT), (0.55, CODE, 0.62, "")]
        failures: list[Any] = []
        kept, still_refused = await grpc_server.RAGServiceServicer._keep_visible_knowledge(  # noqa: SLF001
            PID, streams, refused, failures, line=NO_LINE,
        )
        return kept, still_refused, failures

    async def test_a_hidden_entry_is_neither_evidence_nor_named_as_the_nearest_miss(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        kept, refused, failures = await self._keep(monkeypatch, _Graph())
        assert [row["id"] for row in kept[0]] == [CODE, SHOWN], "the branch's revision became evidence"
        assert refused == [(0.55, CODE, 0.62, "")], (
            "the empty answer names its nearest miss — never a hidden entry, nor another line's text"
        )
        assert not failures

    async def test_an_unanswerable_question_drops_knowledge_keeps_code_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        kept, _refused, failures = await self._keep(monkeypatch, _Graph(down=True))
        assert [row["payload"]["fqn"] for row in kept[0]] == [CODE]
        assert failures, "a withheld answer must be declared, or it reads as 'nothing found'"
        assert failures[0].get("kind") == "visibility"


# ---------------------------------------------------------------------------------------------
# api-gateway: the search routes
# ---------------------------------------------------------------------------------------------


def _gateway(graph: _Graph) -> FastAPI:
    from api_gateway.routes.search import router

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    async def _search(request: Any, **_: Any) -> Any:  # noqa: ANN401
        hits = {
            KNOWLEDGE_COLLECTION: [_VHit(_VFqn(SHOWN)), _VHit(_VFqn(HIDDEN)), _branch_hit()],
            CODE_ELEMENTS: [_VHit(_VFqn(CODE), score=0.5)],
        }.get(request.collection_name, [])
        return MagicMock(results=hits)

    pool = MagicMock()
    pool.graph = graph
    pool.vector = MagicMock()
    pool.vector.search = _search
    pool.vector.text_search = _search
    app.state.grpc_pool = pool
    app.include_router(router)
    return app


async def _get(app: FastAPI, url: str) -> Any:  # noqa: ANN401
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(url)


class TestTheGatewayRoutes:
    async def test_semantic_search_returns_code_and_visible_knowledge_as_the_caller(self) -> None:
        graph = _Graph()
        response = await _get(_gateway(graph), f"/api/v1/projects/{PID}/semantic-search?q=repo")
        assert response.status_code == 200
        rows = response.json()["results"]
        fqns = [row["fqn"] for row in rows]
        assert HIDDEN not in fqns
        assert fqns.count(SHOWN) == 1, "the branch's revision reached the caller beside the head"
        assert "the branch's words" not in [row["text"] for row in rows]
        assert CODE in fqns
        assert graph.asked[0].caller_user_id == "u-1", "an owner still finds their own drafts"

    async def test_token_search_withholds_with_a_reason_when_it_cannot_ask(self) -> None:
        response = await _get(
            _gateway(_Graph(down=True)), f"/api/v1/projects/{PID}/token-search?q=repo",
        )
        assert response.status_code == 503
        assert "withheld" in response.json()["detail"]

    async def test_token_search_hands_on_no_other_line_s_text(self) -> None:
        response = await _get(_gateway(_Graph()), f"/api/v1/projects/{PID}/token-search?q=repo")
        assert response.status_code == 200
        assert "the branch's words" not in [row["text"] for row in response.json()["results"]]

    async def test_knowledge_similar_hands_on_no_other_line_s_title(self) -> None:
        from api_gateway.routes import knowledge as knowledge_routes

        app = _gateway(_Graph())
        app.include_router(knowledge_routes.router)
        app.dependency_overrides[knowledge_routes._view.dependency] = lambda: None  # noqa: SLF001
        response = await _get(app, f"/api/v1/projects/{PID}/knowledge-similar?q=repo&bar=relevance")
        assert response.status_code == 200, response.text
        titles = [row["title"] for row in response.json()["results"]]
        assert "the branch's title" not in titles
        assert titles == ["t"]

    async def test_every_route_asks_on_the_line_its_caller_stated(self) -> None:
        """The listing's coordinates (branch, repo_id, base, task_id) reach graph-service from all three routes and
        from the mention check, which reads the body of that line's text."""
        from api_gateway.routes import knowledge as knowledge_routes

        graph = _Graph()
        app = _gateway(graph)
        app.include_router(knowledge_routes.router)
        app.dependency_overrides[knowledge_routes._view.dependency] = lambda: None  # noqa: SLF001
        line = "branch=feat%2Fx&repo_id=r-1&base=" + "b" * 40 + "&task_id=t-1"
        for url in (
            f"/api/v1/projects/{PID}/semantic-search?q=repo&{line}",
            f"/api/v1/projects/{PID}/token-search?q=repo&{line}",
            f"/api/v1/projects/{PID}/knowledge-similar?q=repo&bar=relevance&must_mention=t&{line}",
        ):
            assert (await _get(app, url)).status_code == 200, url
        assert len(graph.asked) == 4, "three routes and the mention check"
        assert {(a.branch, a.repo_id, a.task_id, a.base) for a in graph.asked} == {
            ("feat/x", "r-1", "t-1", "b" * 40),
        }
        assert [a.fqns_only for a in graph.asked] == [True, True, True, False], "the mention check reads bodies"


class TestTheServicer:
    """BR-4.5b: the real servicer, the domain stubbed — the line the request states reaches the read it picks, under
    the product's switch; switched off, the read is told no line."""

    @pytest.mark.parametrize(("fqns_only", "read"), [(True, "visible_texts"), (False, "get_knowledge_batch")])
    async def test_the_request_s_line_reaches_the_domain(self, fqns_only: bool, read: str) -> None:
        from unittest.mock import patch

        from graph_service.domain import visibility
        from graph_service.domain.knowledge import reads as knowledge_reads
        from graph_service.servicer import GraphServiceImpl

        servicer = GraphServiceImpl(repository=MagicMock())
        domain = AsyncMock(return_value={"entries": []})
        request = GetKnowledgeBatchRequest(
            project_id=PID, fqns=[SHOWN], fqns_only=fqns_only, branch="feat/x", repo_id="r-1", task_id="t-1",
            base="b" * 40,
        )
        with patch.object(knowledge_reads, read, domain), \
                patch("graph_service.knowledge_read_rpcs.settings.branch_scoped_reads", new=True):
            await servicer.get_knowledge_batch(request)
        assert domain.await_args is not None
        assert domain.await_args.kwargs["line"] == visibility.ReaderLine("feat/x", "r-1", "t-1", "b" * 40)
        with patch.object(knowledge_reads, read, domain), \
                patch("graph_service.knowledge_read_rpcs.settings.branch_scoped_reads", new=False):
            await servicer.get_knowledge_batch(request)
        assert domain.await_args is not None
        assert domain.await_args.kwargs["line"] is None, "the switch is off: no line, every branch"
