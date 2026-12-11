"""An imported entry reaches the files its source said it rests on, as a written one does (`:TOUCHED`).

`store_knowledge` turns an entry's citation into `:TOUCHED` edges (`link_touched_files`), so the entry
arrives for whoever opens a file the work touched. An import carried the citation itself
(`provenance_files`, replayed by `carried_state`) and wrote no edge from it. Measured 2026-10-23: the
live keycloak project holds 762 such edges on 264 entries; the same entries imported into
`keycloak-bench` held 0 (`knowledge/note/18fd78b5aa61439a89838c13c7ee18bc`). An imported base was
therefore delivered more narrowly than its source, and nothing said so.

The double answers only what `file_scope` asks, as the one for `store_knowledge` does
(`test_touched_edges_join_capture_to_delivery.py`): a citation reaches a file through the resolver
every path road uses, or not at all. That the write and the check behave on a real store is pinned
by `tests/integration/test_an_imported_entry_arrives_bound_neo4j.py`.
"""

from __future__ import annotations

import json
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.graph.v1 import ImportKnowledgeRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope
from graph_service.domain.knowledge import imports as knowledge_imports
from graph_service.domain.provenance import MAX_CITED_FILES, NO_CITATION, Citation
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl

PID = "p"
FQN = f"{PID}::knowledge/note/n1"
FILES = {
    "keycloak-bench/services/A.java": f"{PID}::file/keycloak-bench/services/A.java",
    "keycloak-bench/docs/B.md": f"{PID}::file/keycloak-bench/docs/B.md",
}
TOUCHED_WRITE = "MERGE (k)-[r:TOUCHED]"


class _Repo:
    """A graph holding `FILES` of project `p`; the entry holds a `:TOUCHED` edge when `touched`."""

    def __init__(self, *, touched: bool = False, write_fails: bool = False) -> None:
        self.touched = touched
        self.write_fails = write_fails
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, dict(params)))
        if cypher == file_scope.PATH_FILES_CYPHER:
            return [
                {"path": w["path"], "layer": PID, "fqn": fqn, "stored": stored, "modules": []}
                for w in params["wanted"] for stored, fqn in FILES.items() if stored in w["spellings"]
            ]
        if cypher == file_scope.PATH_SUFFIX_FILES_CYPHER:
            return [
                {"path": w["path"], "layer": PID, "fqn": fqn, "stored": stored, "modules": []}
                for w in params["wanted"] for stored, fqn in FILES.items() if fqn.endswith(w["suffix"])
            ]
        if TOUCHED_WRITE in cypher:
            if self.write_fails:
                raise RuntimeError("Neo4j refused the write")
            return [{"linked": len(params["files"])}]
        if cypher == knowledge_imports.HOLDS_TOUCHED_CYPHER:
            return [{"touched": self.touched}]
        return []

    def writes(self) -> list[dict[str, Any]]:
        return [params for cypher, params in self.queries if TOUCHED_WRITE in cypher]


def _repo(fake: _Repo) -> Neo4jRepository:
    return cast("Neo4jRepository", fake)


CITATION = Citation(["keycloak-bench/services/A.java", "docs/B.md"], ("keycloak-bench",))


def _landed(**over: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"final_fqn": FQN, "was_unchanged": False, "link_error": "", **over}


@pytest.mark.asyncio
class TestTheCitationOfAnImportedEntry:
    async def test_a_new_entry_reaches_the_files_it_cites(self) -> None:
        fake = _Repo()
        linked = await knowledge_imports.link_imported_citation(
            _repo(fake), PID, _landed(), CITATION, {"provenance_source": "session"},
        )
        assert linked == {"cited_link_count": 2}
        (write,) = fake.writes()
        assert sorted(write["files"]) == sorted(FILES.values())
        assert write["source"] == "session"

    async def test_an_edge_whose_source_said_nothing_names_the_import(self) -> None:
        fake = _Repo()
        await knowledge_imports.link_imported_citation(_repo(fake), PID, _landed(), CITATION, {})
        assert fake.writes()[0]["source"] == "import"

    async def test_a_tombstone_reaches_nothing(self) -> None:
        fake = _Repo()
        linked = await knowledge_imports.link_imported_citation(
            _repo(fake), PID, _landed(), CITATION, {"deleted_at": "2026-10-01T00:00:00Z"},
        )
        assert linked == {"cited_link_count": 0}
        assert fake.queries == []

    @pytest.mark.parametrize("citation", [NO_CITATION, Citation([])])
    async def test_an_entry_the_bundle_cites_nothing_for_is_left_as_it_is(self, citation: Citation) -> None:
        fake = _Repo()
        linked = await knowledge_imports.link_imported_citation(_repo(fake), PID, _landed(), citation, {})
        assert linked == {"cited_link_count": 0}
        assert fake.queries == []

    async def test_an_entry_the_import_did_not_land_is_not_linked(self) -> None:
        fake = _Repo()
        linked = await knowledge_imports.link_imported_citation(_repo(fake), PID, _landed(final_fqn=""), CITATION, {})
        assert linked == {"cited_link_count": 0}
        assert fake.queries == []

    async def test_a_repeat_of_a_complete_import_writes_nothing(self) -> None:
        # Control for the case below: an unchanged entry that reaches its files stays untouched.
        fake = _Repo(touched=True)
        linked = await knowledge_imports.link_imported_citation(
            _repo(fake), PID, _landed(was_unchanged=True), CITATION, {},
        )
        assert linked == {"cited_link_count": 0}
        assert fake.writes() == []

    async def test_a_repeat_links_an_entry_an_earlier_import_left_without_edges(self) -> None:
        # Every imported entry before this change: the citation on the node, no edge from it.
        fake = _Repo(touched=False)
        linked = await knowledge_imports.link_imported_citation(
            _repo(fake), PID, _landed(was_unchanged=True), CITATION, {},
        )
        assert linked == {"cited_link_count": 2}

    async def test_a_citation_that_could_not_be_written_is_named_beside_the_documents_cause(self) -> None:
        fake = _Repo(write_fails=True)
        linked = await knowledge_imports.link_imported_citation(
            _repo(fake), PID, _landed(link_error="linking failed: no pattern"), CITATION, {},
        )
        assert linked["cited_link_count"] == 0
        assert "linking failed: no pattern" in linked["link_error"]
        assert "cited files" in linked["link_error"]
        assert "Neo4j refused the write" in linked["link_error"]


class TestWhatTheBundleCites:
    def test_nothing_said_is_none(self) -> None:
        assert knowledge_imports.carried_citation({}) is None
        assert knowledge_imports.carried_citation(None) is None

    def test_cites_nothing_is_an_empty_list(self) -> None:
        assert knowledge_imports.carried_citation({"provenance_files": "[]"}) == []

    def test_the_files_come_back_as_the_source_recorded_them(self) -> None:
        files = ["keycloak-bench/a.java", "docs/b.md"]
        assert knowledge_imports.carried_citation({"provenance_files": json.dumps(files)}) == files

    def test_no_more_files_than_any_writer_records(self) -> None:
        # Every writer of `provenance_files` caps it; a bundle edited by hand is held to the same
        # bound, so one entry's linking costs at most this many resolutions.
        files = [f"f{i}.java" for i in range(MAX_CITED_FILES + 30)]
        assert knowledge_imports.carried_citation({"provenance_files": json.dumps(files)}) == files[:MAX_CITED_FILES]


# --- the RPC: the citation is read with the target's repository roots, the receipt carries it ---


def _servicer() -> GraphServiceImpl:
    return GraphServiceImpl(repository=cast("Neo4jRepository", object()), audit=NullAuditEmitter())


def _request(carried: dict[str, str]) -> ImportKnowledgeRequest:
    return ImportKnowledgeRequest(
        project_id=PID, target_fqn=FQN, source_fqn="src::knowledge/note/n1",
        entry_type="note", title="t", content="c", carried_state=carried,
    )


@pytest.mark.asyncio
class TestTheImportRpc:
    async def test_the_receipt_counts_the_cited_files_reached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        asked: list[str] = []
        seen: list[tuple[Citation, dict[str, str]]] = []

        async def roots(_host: str, project_id: str) -> tuple[str, ...]:
            asked.append(project_id)
            return ("keycloak-bench",)

        async def landed(*_a: Any, **_k: Any) -> dict[str, Any]:  # noqa: ANN401
            return {"final_fqn": FQN, "was_renamed": False, "suffix_hash": "", "link_error": ""}

        async def link(_repo: Any, _pid: str, _result: Any, citation: Citation, carried: Any) -> dict[str, Any]:  # noqa: ANN401
            seen.append((citation, dict(carried)))
            return {"cited_link_count": 3}

        monkeypatch.setattr("graph_service.knowledge_write_rpcs.repository_roots.repo_roots", roots)
        monkeypatch.setattr("graph_service.knowledge_write_rpcs.prior_state", AsyncMock(return_value=None))
        monkeypatch.setattr("graph_service.domain.knowledge.imports.import_knowledge", landed)
        monkeypatch.setattr("graph_service.domain.knowledge.imports.link_imported_citation", link)
        carried = {"provenance_files": json.dumps(["docs/B.md"]), "provenance_source": "seed"}
        resp = await _servicer().import_knowledge(_request(carried))
        assert resp.cited_link_count == 3
        assert asked == [PID]
        ((citation, passed),) = seen
        assert list(citation.paths or ()) == ["docs/B.md"]
        assert tuple(citation.repo_roots) == ("keycloak-bench",)
        assert passed == carried

    async def test_an_entry_citing_nothing_costs_no_lookup_of_the_roots(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        asked: list[str] = []

        async def roots(_host: str, project_id: str) -> tuple[str, ...]:
            asked.append(project_id)
            return ()

        async def landed(*_a: Any, **_k: Any) -> dict[str, Any]:  # noqa: ANN401
            return {"final_fqn": FQN, "was_renamed": False, "suffix_hash": ""}

        monkeypatch.setattr("graph_service.knowledge_write_rpcs.repository_roots.repo_roots", roots)
        monkeypatch.setattr("graph_service.knowledge_write_rpcs.prior_state", AsyncMock(return_value=None))
        monkeypatch.setattr("graph_service.domain.knowledge.imports.import_knowledge", landed)
        resp = await _servicer().import_knowledge(_request({}))
        assert resp.cited_link_count == 0
        assert asked == []
