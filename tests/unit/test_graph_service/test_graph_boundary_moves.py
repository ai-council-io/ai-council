"""What each moved query gained by moving (ADR-078).

One file rather than four, because the moves share a subject: a projection that
lived outside graph-service could not carry the rules that live inside it, and
the tests below are about the rules, not about the SQL-shaped detail of each
query. The ticket projection is big enough to have its own file
(`test_tickets_domain.py`).

Every case here would have passed on the old code by accident or not been
expressible at all — which is the point. A test that only says "the query
returns rows" is a test the old, wrong query also passed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import pytest
from graph_service.domain import (
    graph_view,
    knowledge_gaps,
    search,
    technology,
    visibility,
)
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.knowledge import reads as knowledge_reads

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class _FakeRepo:
    """Records what it was asked; answers with canned rows per call."""

    def __init__(self, answers: list[list[dict[str, Any]]] | None = None) -> None:
        self._answers = list(answers or [])
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_FakeRepo]:
        """A reader's base may leave a question for the branch sweep; no read here sends one."""
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((cypher, params))
        if self._answers:
            return self._answers.pop(0)
        return []

    @property
    def last_cypher(self) -> str:
        return self.calls[-1][0]

    @property
    def last_params(self) -> dict[str, Any]:
        return self.calls[-1][1]


_GUARD_TERMS = (
    "deleted_at IS NULL",
    "archived_at IS NULL",
    "provisional_until IS NULL",
    "draft_owner_id = $uid",
)


class TestKnowledgeGapsCountsOnlyVisibleKnowledge:
    """The quietest form of the defect, and the reason it went unnoticed.

    The orchestrator's own query counted `DOCUMENTS` edges from ANY
    `:KnowledgeEntry`. An entity documented solely by a deleted entry, an
    unadopted provisional draft or somebody else's private one therefore read as
    covered and was dropped from the report — so the product stayed SILENT about
    a gap it could see. An absent suggestion looks exactly like a project that is
    well documented, which is why no one ever filed it.
    """

    @pytest.mark.parametrize("term", _GUARD_TERMS)
    def test_the_count_carries_every_visibility_term(self, term: str) -> None:
        # The query is BUILT now, so the check runs the builder rather than reading a
        # constant: what a call produces is the thing that has to carry the terms.
        assert term in knowledge_gaps._find_gaps_cypher("")

    def test_the_terms_apply_to_the_knowledge_entry(self) -> None:
        assert "k.deleted_at" in knowledge_gaps._KNOWLEDGE_FILTER


class TestBranchScopeIsTheFifthTermAndLandsOnTheEntries:
    """Four of the five read predicates were here; the fifth was not expressible.

    `FindKnowledgeGapsRequest` carried no branch field until 2026-08-24, so no caller
    could pass one — the omission was a missing parameter, not a forgotten call site.
    Under branch scoping the report then answered from the default-branch view: an
    entity documented only on a feature branch read as an undocumented gap, and the
    reader's rational response to a gap is to write the documentation again.
    """

    PREDICATE = "EXISTS { MATCH (k)-[a:ANCHORED_IN]->(b:Branch) }"

    def test_it_narrows_the_clause_that_selects_entries(self) -> None:
        built = knowledge_gaps._find_gaps_cypher(self.PREDICATE)
        entry_clause = next(c for c in built.split("WHERE") if "ANCHORED_IN" in c)

        assert "k.deleted_at IS NULL" in entry_clause, (
            "the branch term landed somewhere other than beside the other four"
        )

    def test_it_does_not_narrow_the_count_check(self) -> None:
        """The subtle half. This query has four `WHERE`s and the last one before
        `RETURN` tests `knowledge_count = 0`. Appending the predicate there — the shape
        the two single-`WHERE` context queries use — compiles, runs, and answers about
        a different thing."""
        built = knowledge_gaps._find_gaps_cypher(self.PREDICATE)
        after_count = built.split("WITH n, importance, count(k)")[1]

        assert "ANCHORED_IN" not in after_count

    def test_an_unscoped_read_carries_no_branch_term(self) -> None:
        """Control: `branch_scoped_reads` off must leave the query exactly as it was,
        or the switch is not a switch."""
        assert "ANCHORED_IN" not in knowledge_gaps._find_gaps_cypher("")
        assert knowledge_gaps._KNOWLEDGE_WHERE_SLOT not in knowledge_gaps._find_gaps_cypher("")

    @pytest.mark.asyncio
    async def test_the_scope_decision_reaches_the_shared_entry_point(self) -> None:
        """Derived from the seam, not from this function: every narrowed read asks
        `visibility.scope_for_read`, and that is where "is this read narrowed" is
        decided once instead of per module."""
        seen: dict[str, Any] = {}

        async def _spy(_store: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            seen.update(kwargs)
            return visibility.ReadScope(unfiltered_reason="stubbed")

        with patch.object(visibility, "scope_for_read", _spy):
            await knowledge_gaps.find_knowledge_gaps(
                _FakeRepo(), "p", line=visibility.ReaderLine(branch="feature/x", repo_id="r-1", task_id="t-1"),
                apply_branch_scope=True,
            )

        assert seen == {
            "project_id": "p", "line": visibility.ReaderLine(branch="feature/x", repo_id="r-1", task_id="t-1"),
            "apply_branch_scope": True,
        }

    @pytest.mark.asyncio
    async def test_the_scope_parameters_are_bound(self) -> None:
        """A predicate spliced into the text and not bound is a query that raises at
        Neo4j — the failure mode that looks like an outage rather than a filter."""
        repo = _FakeRepo()

        async def _spy(_store: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            return visibility.ReadScope(branch_fqns=["p::branch/main"])

        with patch.object(visibility, "scope_for_read", _spy):
            await knowledge_gaps.find_knowledge_gaps(repo, "p", apply_branch_scope=True)

        assert repo.last_params["branch_fqns"] == ["p::branch/main"]
        assert "ANCHORED_IN" in repo.last_cypher

    @pytest.mark.asyncio
    async def test_the_readers_identity_is_bound(self) -> None:
        repo = _FakeRepo()
        await knowledge_gaps.find_knowledge_gaps(repo, "p", caller_user_id="u-1")
        assert repo.last_params["uid"] == "u-1"

    @pytest.mark.asyncio
    async def test_rows_without_an_fqn_are_dropped(self) -> None:
        repo = _FakeRepo([[
            {"fqn": "p::mod/a", "name": "a", "node_type": "Class", "importance": 9},
            {"fqn": "", "name": "", "node_type": "", "importance": 4},
        ]])
        out = await knowledge_gaps.find_knowledge_gaps(repo, "p")
        assert [g["fqn"] for g in out["gaps"]] == ["p::mod/a"]
        assert out["gaps"][0]["importance"] == 9


class TestKnowledgeBatchIsADeliveryRead:
    """The curator composes merged bodies from this.

    Its own query had no predicate, and the per-entry fallback it used instead
    (`get_knowledge`) is the DETAIL read — which deliberately returns a
    soft-deleted or archived entry, because someone opening one in order to
    restore it has to see it. Composing a merged body from that read meant a
    hidden entry's text could be republished inside a visible one.
    """

    @pytest.mark.parametrize("term", _GUARD_TERMS)
    def test_it_carries_every_visibility_term(self, term: str) -> None:
        assert term in knowledge_reads._knowledge_batch_cypher(knowledge_reads._UNSCOPED_BATCH)

    def test_the_detail_read_deliberately_does_not(self) -> None:
        """The contrast that makes the case above meaningful.

        If both reads were guarded identically, one of them would be wrong: an
        entry cannot be restored from a screen that refuses to show it.
        """
        # `k.`, not bare `deleted_at`: the contradictions projection filters the
        # OTHER side of a CONTRADICTS edge (`o.deleted_at`), which is a different
        # entry and a different rule.
        assert "k.deleted_at IS NULL" not in knowledge_queries.GET_KNOWLEDGE_CYPHER
        assert "k.deleted_at IS NULL" in knowledge_reads._knowledge_batch_cypher(knowledge_reads._UNSCOPED_BATCH)

    @pytest.mark.asyncio
    async def test_asking_about_nothing_asks_the_graph_nothing(self) -> None:
        repo = _FakeRepo()
        batch = await knowledge_reads.get_knowledge_batch(
            cast("Neo4jRepository", repo), "p", [], line=None,
        )
        assert batch == {"entries": []}
        assert repo.calls == []

    @pytest.mark.asyncio
    async def test_the_fqns_are_bound_as_a_list_not_a_json_string(self) -> None:
        """`k.fqn IN $fqns` against a string matches nothing, silently."""
        repo = _FakeRepo()
        await knowledge_reads.get_knowledge_batch(
            cast("Neo4jRepository", repo), "p", ["a", "b"], "u-1", line=None,
        )
        # Qualified on the way in: `qualify_fqn` accepts the short form every surface
        # prints and canonicalises it before the query. What this test is about is the
        # TYPE — a list, because `k.fqn IN $fqns` against a string matches nothing.
        assert repo.last_params["fqns"] == ["p::a", "p::b"]
        assert repo.last_params["uid"] == "u-1"


class TestTheEgoGraphDrawsSomething:
    """AF-98. `repo.traverse` returned rows whose only key was `path`.

    The mapper read `row["fqn"]` off them, so every node came back with an empty
    id and label, and `edges` was hard-coded to `[]`. Both entry points — the
    UI's "show in graph" and the MCP `get_dependency_graph(start_fqn=…)` — drew
    an unusable picture.
    """

    @pytest.mark.asyncio
    async def test_nodes_have_identities_and_edges_exist(self) -> None:
        repo = _FakeRepo([[
            {
                "a_fqn": "p::pkg/a", "a_name": "a", "a_type": "CodePackage",
                "b_fqn": "p::pkg/b", "b_name": "b", "b_type": "CodePackage",
                "rel_type": "DEPENDS_ON", "weight": 3,
            },
        ]])
        out = await graph_view._ego_graph(
            repo, "p", "p::pkg/a", "DEPENDS_ON", 2, include_tests=False,
        )
        assert {n["fqn"] for n in out["nodes"]} == {"p::pkg/a", "p::pkg/b"}
        assert all(n["id"] and n["label"] and n["node_type"] for n in out["nodes"])
        assert out["edges"] == [{
            "source": "p::pkg/a", "target": "p::pkg/b",
            "edge_type": "DEPENDS_ON", "weight": 3.0,
        }]

    @pytest.mark.asyncio
    async def test_the_walk_is_scoped_to_the_project(self) -> None:
        """The old traversal named no project at all, so an FQN shared by two
        projects walked into whichever one the database reached first."""
        repo = _FakeRepo([[]])
        await graph_view._ego_graph(
            repo, "p", "p::pkg/a", "DEPENDS_ON", 2, include_tests=False,
        )
        cypher, params = repo.calls[0]
        assert "n.project_id = $pid" in cypher
        assert params["pid"] == "p"

    @pytest.mark.asyncio
    async def test_an_isolated_entity_renders_as_itself(self) -> None:
        """"Nothing depends on this" and "this does not exist" must differ."""
        repo = _FakeRepo([
            [],  # no neighbourhood
            [{"a_fqn": "p::pkg/lonely", "a_name": "lonely", "a_type": "CodePackage"}],
        ])
        out = await graph_view._ego_graph(
            repo, "p", "p::pkg/lonely", "DEPENDS_ON", 2, include_tests=False,
        )
        assert [n["fqn"] for n in out["nodes"]] == ["p::pkg/lonely"]
        assert out["edges"] == []

    @pytest.mark.asyncio
    async def test_the_walk_is_undirected(self) -> None:
        """An ego view includes what depends on you.

        A directed walk would answer a question neither entry point is asking
        and hide half the neighbours depending on which way the arrow points.
        """
        repo = _FakeRepo([[]])
        await graph_view._ego_graph(
            repo, "p", "p::pkg/a", "DEPENDS_ON", 2, include_tests=False,
        )
        assert "]-(other)" in repo.calls[0][0]
        assert "]->(other)" not in repo.calls[0][0]

    @pytest.mark.asyncio
    async def test_test_sources_are_excluded_unless_asked_for(self) -> None:
        repo = _FakeRepo([[]])
        await graph_view._ego_graph(
            repo, "p", "p::pkg/a", "DEPENDS_ON", 2, include_tests=False,
        )
        assert "is_test" in repo.calls[0][0]

        repo = _FakeRepo([[]])
        await graph_view._ego_graph(
            repo, "p", "p::pkg/a", "DEPENDS_ON", 2, include_tests=True,
        )
        assert "is_test" not in repo.calls[0][0]

    @pytest.mark.asyncio
    async def test_both_views_share_one_row_mapper(self) -> None:
        """The drift that produced AF-98 was two mappers for one picture."""
        row = {
            "a_fqn": "x", "a_name": "x", "a_type": "Class",
            "b_fqn": "y", "b_name": "y", "b_type": "Class",
            "rel_type": "CALLS", "weight": 1,
        }
        whole = await graph_view.get_project_graph(_FakeRepo([[row]]), "p")
        ego = graph_view._graph_from_rows([row])
        # The invariant is about the PICTURE — one mapper, so the two views
        # cannot disagree about what a row is. The envelope carries more than
        # the picture (AF-245 added `start_fqn`, naming the node an ego view is
        # centred on), and comparing whole dicts would make every future
        # envelope key read as mapper drift.
        assert whole["nodes"] == ego["nodes"]
        assert whole["edges"] == ego["edges"]


class TestResolveEntityFiles:
    @pytest.mark.asyncio
    async def test_a_method_reaches_its_own_file_not_its_class_s(self) -> None:
        """A method has no `(:File)-[:DEFINES]->` edge of its own, and its file is its OWN.

        The hop through the class (`HAS_METHOD`) once gave every method a file, and gave a method
        written in another file (a Rust `impl`, a Kotlin extension) the class's file — defect
        bd3dc00b, fixed 2026-11-18: the entity's own `file_path` decides, a module's file comes
        through `MAPPED_TO`.
        """
        repo = _FakeRepo([[]])
        await search.resolve_entity_files(repo, "p", ["p::mod/C.m"])
        assert "HAS_METHOD" not in repo.last_cypher
        assert "n.file_path" in repo.last_cypher and "MAPPED_TO" in repo.last_cypher

    @pytest.mark.asyncio
    async def test_entities_with_no_file_are_omitted_not_blanked(self) -> None:
        repo = _FakeRepo([[
            {"fqn": "p::mod/a", "file_path": "src/a.py"},
            {"fqn": "p::mod/b", "file_path": None},
        ]])
        out = await search.resolve_entity_files(repo, "p", ["p::mod/a", "p::mod/b"])
        assert out["files"] == {"p::mod/a": "src/a.py"}

    @pytest.mark.asyncio
    async def test_the_fqns_cross_as_a_list(self) -> None:
        """They used to cross as a comma-joined string the Cypher re-split.

        An FQN containing a comma would have been torn in half; the wire can
        carry a list now, so it does.
        """
        repo = _FakeRepo([[]])
        await search.resolve_entity_files(repo, "p", ["a", "b"])
        assert repo.last_params["fqns"] == ["a", "b"]


class TestTechnologies:
    @pytest.mark.asyncio
    async def test_one_projection_now_serves_both_callers(self) -> None:
        """It was spelled out identically in api-gateway and rag-service."""
        repo = _FakeRepo([[{"name": "fastapi", "category": "backend_framework"}]])
        out = await technology.get_technologies(repo, "p")
        assert out["technologies"][0]["name"] == "fastapi"
        assert repo.last_params["pid"] == "p"

    @pytest.mark.asyncio
    async def test_the_order_is_the_one_both_surfaces_relied_on(self) -> None:
        repo = _FakeRepo([[]])
        await technology.get_technologies(repo, "p")
        assert "ORDER BY t.category, t.confidence DESC, t.name" in repo.last_cypher
