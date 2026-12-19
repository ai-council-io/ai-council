"""A search filter either narrows the answer or refuses — it never quietly widens it.

Measured 2026-09-22 on the local stand (`knowledge/note/e67d557cb6a246c3a6f4e5e94ccff39c`):

    search_code(spring-petclinic, label="Table", query="")  -> 30 rows: Directory, File, Branch...
    search_code(spring-petclinic, label="Class", query="")  -> 15 rows, all Class   (control)

`Table` was not in the hand-typed `_VALID_LABELS`, and a label outside it became an empty string —
the query ran with no filter at all and the caller read thirty non-tables as "the tables".

And the same line had a second hole. With no label the query was `MATCH (n)`, so it reached
`:KnowledgeEntry` and `:Convention` nodes, which only their own readers may serve (ADR-078) —
through the gateway, `q="decision/"` returned 50 of 50 knowledge entries: drafts and deleted ones
included, past the predicate that decides who may see them. Opening the label check to "any label
the graph holds" would have made that hole addressable by name, so both close together.

These tests drive the real domain function against a repository that answers the label catalog
and records the search it is asked to run.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import SearchEntitiesRequest
from ai_council_shared.graph_labels import GOVERNED_LABELS, governed_exclusion, project_scope_match
from graph_service.domain import search
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status

#: What `CALL db.labels()` answers on the fake graph — the labels the analysis actually wrote.
_CATALOG = ["Entity", "Class", "Function", "Table", "DataSource", "Label", "KnowledgeEntry", "Convention"]


class _Graph:
    """Answers the label catalog and records searches, returning an empty page."""

    def __init__(self, catalog: list[str] | None = None) -> None:
        self.catalog = list(_CATALOG if catalog is None else catalog)
        self.searches: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher == search.LABEL_CATALOG_CYPHER:
            return [{"label": label} for label in self.catalog]
        if cypher == search.REPO_SEGMENTS_CYPHER:
            return []
        self.searches.append(cypher)
        return [{"results": [], "total": 0}]


async def _search(graph: _Graph, *, label: str = "", query: str = "", filters: dict[str, str] | None = None) -> None:
    await search.search_entities(graph, "p1", query, label=label, filters=filters)  # type: ignore[arg-type]


class TestTheLabelIsOneTheGraphHolds:
    # The label is a test on the project's own nodes, found through `Entity(project_id)`: written
    # into the pattern, `(n:Table)`, it read every Table of every project (the plan is pinned on a
    # real Neo4j by tests/integration/test_a_read_by_a_code_label_seeks_its_project_neo4j.py).
    async def test_a_label_the_old_allow_list_did_not_know_filters(self) -> None:
        graph = _Graph()
        await _search(graph, label="Table")
        assert len(graph.searches) == 1
        assert graph.searches[0].startswith(project_scope_match("n", "Table"))

    async def test_a_label_the_allow_list_knew_still_filters(self) -> None:
        # The control: the fix must not move the labels that worked.
        graph = _Graph()
        await _search(graph, label="Class")
        assert graph.searches[0].startswith(project_scope_match("n", "Class"))

    async def test_an_unknown_label_is_refused_with_the_nearest_names(self) -> None:
        graph = _Graph()
        with pytest.raises(search.SearchRefusedError) as refused:
            await _search(graph, label="Tabel")
        message = str(refused.value)
        assert "Tabel" in message
        assert "Table" in message
        assert graph.searches == [], "a refused filter must not run the search it would have widened"

    async def test_a_label_in_another_case_resolves_when_only_one_fits(self) -> None:
        graph = _Graph()
        await _search(graph, label="table")
        assert graph.searches[0].startswith(project_scope_match("n", "Table"))

    async def test_a_label_that_is_not_an_identifier_never_reaches_the_query(self) -> None:
        graph = _Graph()
        with pytest.raises(search.SearchRefusedError):
            await _search(graph, label="Class) DETACH DELETE (n")
        assert graph.searches == []

    @pytest.mark.parametrize("label", sorted(GOVERNED_LABELS))
    async def test_a_governed_label_is_refused_and_named_where_it_is_read(self, label: str) -> None:
        graph = _Graph()
        with pytest.raises(search.SearchRefusedError) as refused:
            await _search(graph, label=label)
        # Named, not "the call that serves it": a governed label with no reader of its own leaves the
        # refusal pointing nowhere — the search's map of readers must grow with the governed set.
        assert label in search._GOVERNED_READERS, f"no reader is named for governed `{label}`"
        assert search._GOVERNED_READERS[label] in str(refused.value)
        assert graph.searches == []


class TestNoSearchReachesAGovernedNode:
    @pytest.mark.parametrize(("query", "label"), [("decision/", ""), ("", ""), ("owner", "Table")])
    async def test_every_search_states_the_governed_exclusion(self, query: str, label: str) -> None:
        graph = _Graph()
        await _search(graph, query=query, label=label)
        assert governed_exclusion("n") in graph.searches[0]

    async def test_a_search_without_a_label_seeks_the_project_index(self) -> None:
        # `MATCH (n) WHERE n.project_id = $pid` is an AllNodesScan of the whole store; every node
        # carries `:Entity` and `Entity(project_id)` is indexed (ADR-117).
        graph = _Graph()
        await _search(graph, query="owner")
        assert graph.searches[0].startswith(project_scope_match("n", None))
        assert "MATCH (n)" not in graph.searches[0]


class TestAPropertyFilterNarrowsOrRefuses:
    async def test_an_unknown_filter_key_is_refused(self) -> None:
        graph = _Graph()
        with pytest.raises(search.SearchRefusedError) as refused:
            await _search(graph, query="x", filters={"framwork": "spring"})
        assert "framwork" in str(refused.value)
        assert graph.searches == []

    async def test_a_known_filter_key_filters(self) -> None:
        graph = _Graph()
        await _search(graph, query="x", filters={"framework": "spring"})
        assert "n.framework = $filter_0" in graph.searches[0]


class TestTheServicerAnswersARefusalAsTheCallersFault:
    async def test_an_unknown_label_is_invalid_argument(self) -> None:
        servicer = GraphServiceImpl(repository=_Graph())  # type: ignore[arg-type]
        with pytest.raises(GRPCError) as refused:
            await servicer.search_entities(SearchEntitiesRequest(project_id="p1", query="", label="Tabel"))
        assert refused.value.status == Status.INVALID_ARGUMENT
        assert "Table" in (refused.value.message or "")
