"""What the session actually touched must become edges, or the capture leads nowhere.

`provenance_files` records which files a knowledge entry rests on, and it is filled automatically
— the `knowledge-provenance` hook reads the session's own edits and writes them without the agent
naming anything. Until now nothing read that back: there is no reverse index, so "what was done in
this file" had no answer, and the only consumer was the freshness check.

Delivery, meanwhile, travels on `:DOCUMENTS`, built from `affected_patterns` — which the author
writes by hand. So the end that was captured automatically led nowhere, and the end that led
somewhere was recalled. `:TOUCHED` joins them.

The edges are deliberately NOT `:DOCUMENTS`. "The author says this entry is about X" and "the work
touched X" are different claims; a reader has to be able to tell them apart, and a re-analysis has
to know which edges it may sever.

A cited path reaches its `:File` through `file_scope` — the one resolver every path road uses
(ADR-186). The double below answers ONLY the resolver's queries, so a writer that grew its own
lookup again finds no file. That lookup was the road's whole cost: `p ENDS WITH ('/' + n.path)`
planned as a `NodeByLabelScan` over every `:File` of the installation, per path — measured
2026-10-21, 27 of the 33.5 s one `store_knowledge` took.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from graph_service.domain import file_scope
from graph_service.domain.knowledge import provenance_links
from graph_service.domain.knowledge.entries import Citation
from graph_service.domain.knowledge.provenance_links import link_touched_files
from graph_service.repository import Neo4jRepository

TOUCHED_WRITE = "MERGE (k)-[r:TOUCHED]"


def _as_repo(fake: object) -> Neo4jRepository:
    return cast("Neo4jRepository", fake)


class _Repo:
    """A graph holding ``files`` (stored path → fqn) of project ``p``, answering as `file_scope` asks.

    Only the resolver's two queries find a file. Every query is recorded, and the citation write
    answers with the number of files it was handed.
    """

    def __init__(self, files: dict[str, str] | None = None) -> None:
        self.files = files if files is not None else {
            "ai-council/services/a.py": "p::file/ai-council/services/a.py",
            "ai-council/docs/b.md": "p::file/ai-council/docs/b.md",
        }
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, dict(params)))
        if cypher == file_scope.PATH_FILES_CYPHER:
            return [
                {"path": w["path"], "layer": "p", "fqn": fqn, "stored": stored, "modules": []}
                for w in params["wanted"]
                for stored, fqn in self.files.items()
                if stored in w["spellings"]
            ]
        if cypher == file_scope.PATH_SUFFIX_FILES_CYPHER:
            return [
                {"path": w["path"], "layer": "p", "fqn": fqn, "stored": stored, "modules": []}
                for w in params["wanted"]
                for stored, fqn in self.files.items()
                if fqn.endswith(w["suffix"])
            ]
        if TOUCHED_WRITE in cypher:
            return [{"linked": len(params["files"])}]
        return []

    def sent(self, needle: str) -> list[dict[str, Any]]:
        return [params for cypher, params in self.queries if needle in cypher]


@pytest.mark.asyncio
class TestTheCitationBecomesEdges:
    async def test_the_cited_paths_are_the_ones_linked(self) -> None:
        repo = _Repo()

        count = await link_touched_files(
            _as_repo(repo), "p", "knowledge/note/x",
            Citation(["services/a.py", "docs/b.md"]), source="session",
        )

        assert count == 2
        sent = repo.sent(TOUCHED_WRITE)
        assert sent and sent[0]["files"] == [
            "p::file/ai-council/services/a.py", "p::file/ai-council/docs/b.md",
        ]
        assert sent[0]["source"] == "session"

    async def test_the_file_is_found_by_the_one_resolver(self) -> None:
        """The path as the project stores it, through `file_scope` and its repository roots.

        With the roots the repository-relative path is one of the stored spellings, so the index
        lookup finds it and the suffix fallback is never asked.
        """
        repo = _Repo()

        await link_touched_files(
            _as_repo(repo), "p", "knowledge/note/x", Citation(["services/a.py"], ("ai-council",)),
        )

        assert repo.sent(TOUCHED_WRITE)[0]["files"] == ["p::file/ai-council/services/a.py"]
        assert not repo.sent("ENDS WITH w.suffix"), "the stored spelling answered; no fallback"
        assert all(
            "ENDS WITH ('/' + n.path)" not in cypher for cypher, _ in repo.queries
        ), "the citation looked a file up by its own reverse suffix again"

    async def test_a_path_naming_two_files_links_neither(self) -> None:
        """Two repositories holding the same relative path: the resolver answers nothing, and the
        writer does not pick one. An edge to the wrong file is worse than none — nothing
        downstream can tell it from an earned one."""
        repo = _Repo({
            "front/src/index.ts": "p::file/front/src/index.ts",
            "back/src/index.ts": "p::file/back/src/index.ts",
        })

        count = await link_touched_files(_as_repo(repo), "p", "knowledge/note/x", Citation(["src/index.ts"]))

        assert count == 0
        assert repo.sent(TOUCHED_WRITE)[0]["files"] == []

    async def test_a_citation_of_unknown_files_still_replaces_the_old_one(self) -> None:
        """The citation describes the body now stored. Files the graph does not hold yet link to
        nothing — and the edges of the previous citation still go, in the same statement."""
        repo = _Repo({})

        count = await link_touched_files(_as_repo(repo), "p", "knowledge/note/x", Citation(["new/file.py"]))

        assert count == 0
        assert repo.sent(TOUCHED_WRITE)[0]["files"] == []

    async def test_a_rewrite_drops_the_edges_it_no_longer_claims(self) -> None:
        """A citation describes the body now stored, so stale edges must not survive it.

        Without the delete an entry rewritten to cite one file keeps reaching every file it ever
        cited — and reaching MORE code than the work touched is the failure that matters here,
        because nothing downstream can tell an over-reaching edge from an earned one.
        """
        repo = _Repo()

        await link_touched_files(_as_repo(repo), "p", "knowledge/note/x", Citation(["services/a.py"]))

        order = [i for i, (cypher, _) in enumerate(repo.queries) if "TOUCHED" in cypher]
        assert len(order) == 1, "the old edges go inside the statement that writes the new (ADR-193)"
        statement = repo.queries[order[0]][0]
        assert 0 <= statement.find("DELETE old") < statement.find("MERGE (k)-[r:TOUCHED]"), (
            "the delete has to come first"
        )

    async def test_citing_nothing_touches_no_edges_at_all(self) -> None:
        """The opposite input, so a version that always writes cannot pass.

        An empty citation is not an instruction to unlink: `record_knowledge_provenance` refuses
        to store one precisely because "rests on no files" and "nobody has said yet" are different
        states, and this must not quietly turn the second into the first.
        """
        repo = _Repo()

        count = await link_touched_files(_as_repo(repo), "p", "knowledge/note/x", Citation([]))

        assert count == 0
        assert repo.queries == [], "no query at all — not even the delete"

    async def test_blank_entries_in_the_citation_are_not_linked(self) -> None:
        repo = _Repo()

        await link_touched_files(_as_repo(repo), "p", "knowledge/note/x", Citation(["  ", "services/a.py"]))

        [resolved] = repo.sent("f.path IN w.spellings")
        assert [w["path"] for w in resolved["wanted"]] == ["services/a.py"]
        assert repo.sent(TOUCHED_WRITE)[0]["files"] == ["p::file/ai-council/services/a.py"]


class _CreateRepo(_Repo):
    """A repository that also answers the title lookup and the provenance read."""

    def __init__(self, candidates: list[dict[str, Any]] | None = None) -> None:
        super().__init__()
        self.candidates = candidates or []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "MATCH (k:KnowledgeEntry {project_id: $pid, type: $type, title: $title})" in cypher:
            self.queries.append((cypher, dict(params)))
            return self.candidates
        if cypher == provenance_links.READ_PROVENANCE_FILES_CYPHER:
            self.queries.append((cypher, dict(params)))
            return [{"fqn": params.get("fqn"), "entry_fqn": params.get("fqn"), "provenance_files": None}]
        if cypher == provenance_links.SET_PROVENANCE_CYPHER:
            self.queries.append((cypher, dict(params)))
            return [{"fqn": params.get("fqn")}]
        return await super().query(cypher, **params)

    async def upsert_node(self, label: str, fqn: str, props: dict[str, Any]) -> None:
        return None


@pytest.mark.asyncio
class TestBothRoadsBuildTheEdges:
    """Whichever road a write takes, the citation has to reach code the same way.

    Derived from the producer rather than from a list of call sites: the same call is run down
    both roads and required to leave the same trace. An entry that reaches code only when the
    citation happened to arrive by one route is the asymmetry that lost `cited_files` on upsert
    in the first place, one level further along.
    """

    async def test_a_fresh_write_links_what_it_cites(self) -> None:
        from graph_service.domain.knowledge.entries import create_knowledge

        repo = _CreateRepo()
        await create_knowledge(
            _as_repo(repo), "p", "note", "Fresh", "body",
            upsert_by_title=True, citation=Citation(["services/a.py"], ("ai-council",)),
        )

        sent = repo.sent(TOUCHED_WRITE)
        assert sent, "a fresh write built no edges"
        assert sent[0]["files"] == ["p::file/ai-council/services/a.py"]
        assert not repo.sent("ENDS WITH w.suffix"), "the repository roots did not reach the resolver"

    async def test_an_upsert_links_what_it_cites(self) -> None:
        from unittest.mock import AsyncMock, patch

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = _CreateRepo([
            {"fqn": "p/knowledge/note/held", "deleted_at": None, "tags": "[]", "work_ref": ""},
        ])
        with patch(
            "graph_service.domain.knowledge.entries._upsert_existing_entry",
            AsyncMock(return_value={"fqn": "held"}),
        ):
            await create_knowledge(
                _as_repo(repo), "p", "note", "Held", "body",
                upsert_by_title=True, citation=Citation(["services/a.py"], ("ai-council",)),
            )

        sent = repo.sent(TOUCHED_WRITE)
        assert sent, "the upsert road built no edges"
        assert sent[0]["files"] == ["p::file/ai-council/services/a.py"]
        assert not repo.sent("ENDS WITH w.suffix"), "the repository roots did not reach the resolver"
