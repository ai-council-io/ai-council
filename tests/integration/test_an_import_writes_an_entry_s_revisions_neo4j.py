"""An import writes the revisions a bundle carried with an entry (ADR-233, BR-D4; format 1.4, BR-4.3d-2).

The path under test runs from a real source graph to a real target graph, one Neo4j holding both projects: the
domain's export projection, the envelope and the parser (BR-4.3d-1), rag-service's request builder
(``_Run._knowledge``), and the graph servicer's import of it: the domain's ``import_knowledge``, then what the
servicer runs after it (``_after_import``: the request's revisions decoded and ``replay_imported_revisions``).
What must hold, each on an input where the old path answers differently (it wrote no revision at all):

- an entry the import creates gets every revision of the bundle, in its order, through the one revision writer —
  text, authors (resolved to the target's users), ``based_on`` and the tombstone flag;
- each revision stands on its OWN branches of the target, found by name as the entry's anchors are;
- a revision's ``content_hash`` is the hash of its text in the target too, so the ``based_on`` of the revision
  that followed it names a text the target holds;
- a revision none of whose branches the target has is not written (it would be read by everyone), and is counted;
- a revision's citation lands on the revision, and its TOUCHED marks name the revision;
- an entry that already stood here keeps its own texts: the repeat writes none and counts what it did not replay.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD
from ai_council_shared.content_hash import knowledge_content_hash
from ai_council_shared.export import ExportSource, build_export_envelope, fetch_export_subgraph, parse_bundle
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.domain.export_subgraph import fetch_subgraph
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.domain.knowledge.revisions import HeadText, LineText, RevisionAnchor, write_revision
from graph_service.knowledge_write_rpcs import _after_import, _incoming_anchors
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from rag_service.import_authors import AuthorResolution
from rag_service.import_project_knowledge import ImportProgress, _Run

if TYPE_CHECKING:
    from ai_council_proto.ai_council.graph.v1 import ImportKnowledgeRequest
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SRC = "33333333-3333-3333-3333-333333333333"
SRC_REPO = "44444444-4444-4444-4444-444444444444"
TGT = "55555555-5555-5555-5555-555555555555"
TGT_REPO = "66666666-6666-6666-6666-666666666666"
ENTRY = f"{SRC}::knowledge/note/k"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
EDITOR = "aaaaaaaa-0000-0000-0000-000000000002"
EMAILS = {AUTHOR: "author@example.test", EDITOR: "editor@example.test"}
#: The same people as the target Council knows them.
TARGET_USERS = {"author@example.test": "bbbbbbbb-0000-0000-0000-000000000001",
                "editor@example.test": "bbbbbbbb-0000-0000-0000-000000000002"}
CITED_FILE = "app/service.py"


def _hash(content: str, tags: list[str]) -> str:
    return knowledge_content_hash(
        entry_type="note", title="title", content=content, fmt="markdown", tags=tags, affected_patterns=[],
    )


FIRST = _hash("the first text", ["a"])
SECOND = _hash("the second text", ["a"])
OF_X = _hash("the text of x", ["a", "b"])


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _branches(repo: Neo4jRepository, project: str, repo_id: str, names: tuple[str, ...]) -> None:
    await sync_branches(
        repo, project_id=project, repo_id=repo_id,
        branches=[
            BranchSpec(name=name, tip_sha=f"{name}1", is_default=name == "main", tip_move=TIP_MOVE_FORWARD)
            for name in names
        ],
    )


def _on(branch: str) -> RevisionAnchor:
    return RevisionAnchor(branch_fqn=branch_fqn(SRC, SRC_REPO, branch), properties={"anchor_state": "pending"})


async def _source_entry_with_three_revisions(repo: Neo4jRepository) -> None:
    """``k`` on ``main`` with real hashes: its first text kept as revision 1 on ``main`` when ``main`` edited it,
    an edit of ``x`` made from the first text as revision 2 citing a file, a deletion on ``y`` as revision 3."""
    await _branches(repo, SRC, SRC_REPO, ("main", "x", "y"))
    async with repo.write_transaction("KnowledgeEntry") as tx:
        await tx.query(
            "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'note', title: 'title', "
            "content: 'the first text', format: 'markdown', tags: '[\"a\"]', affected_patterns: '[]', "
            "content_hash: $first, author_ids: $authors, created_at: '2026-12-01T00:00:00+00:00', "
            "updated_at: '2026-12-01T00:00:00+00:00'})",
            fqn=ENTRY, pid=SRC, first=FIRST, authors=json.dumps([AUTHOR]),
        )
    outcome = await anchor_entry(
        repo, project_id=SRC, entry_fqn=ENTRY, anchors=[BranchAnchor(repo_id=SRC_REPO, branch="main")],
    )
    assert outcome.written == 1, outcome
    assert await write_revision(repo, project_id=SRC, entry_fqn=ENTRY, source=HeadText(FIRST))
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.content = 'the second text', k.content_hash = $second, "
        "k.based_on = $based_on",
        fqn=ENTRY, second=SECOND, based_on=json.dumps([FIRST]),
    )
    edit = await write_revision(
        repo, project_id=SRC, entry_fqn=ENTRY,
        source=LineText(
            anchors=(_on("x"),), based_on=(FIRST,), title="title", content="the text of x", fmt="markdown",
            tags=("a", "b"), content_hash=OF_X, author_ids=(EDITOR,),
        ),
    )
    assert edit is not None
    await repo.query(
        "MATCH (r:KnowledgeRevision {fqn: $fqn}) SET r.provenance_source = 'session', "
        "r.provenance_files = $files, r.provenance_basis = 'cited'",
        fqn=edit.fqn, files=json.dumps([CITED_FILE]),
    )
    assert await write_revision(
        repo, project_id=SRC, entry_fqn=ENTRY,
        source=LineText(anchors=(_on("y"),), based_on=(SECOND,), author_ids=(EDITOR,), tombstone=True),
    )


class _Stub:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def export_subgraph(self, _request: object) -> object:
        return type("Reply", (), {"json_payload": json.dumps(self._payload)})()


async def _request(repo: Neo4jRepository) -> ImportKnowledgeRequest:
    """The source exported and parsed, and the request rag-service builds for its one entry."""
    payload = await fetch_subgraph(repo, SRC, all_drafts=True)
    subgraph = await fetch_export_subgraph(SRC, _Stub(payload), all_drafts=True)  # type: ignore[arg-type]
    bundle = parse_bundle(build_export_envelope(
        source=ExportSource(project_id=SRC, project_name="p", canonical_url="https://example.test/p", repositories=()),
        exporter_mode="apoc_on_mutation", exporter_version="test", exported_at=datetime(2026, 12, 7, tzinfo=UTC),
        conventions=subgraph.conventions, knowledge_entries=subgraph.knowledge_entries,
        author_resolver=lambda ids: {i: EMAILS[i] for i in ids if i in EMAILS},
    ))
    run = _Run(bundle, TGT, AuthorResolution(email_to_uuid=dict(TARGET_USERS)), {}, ImportProgress())
    (entry,) = bundle.knowledge_entries
    return run._knowledge(entry, "rename")


async def _import(repo: Neo4jRepository, req: ImportKnowledgeRequest) -> dict[str, Any]:
    """What the servicer runs for one request, without the transport and the audit: the entry, then its revisions."""
    result = await import_knowledge(
        repo, project_id=TGT, target_fqn=req.target_fqn, source_fqn=req.source_fqn, entry_type=req.entry_type,
        title=req.title, content=req.content, fmt=req.format, tags=json.loads(req.tags),
        affected_patterns=json.loads(req.affected_patterns), author_ids=json.loads(req.author_ids),
        carried_state=dict(req.carried_state), branches=_incoming_anchors(req.branches),
    )
    # The repository roots come from state-service; the cited paths here are found without them.
    with patch("graph_service.knowledge_write_rpcs.repository_roots.repo_roots", AsyncMock(return_value=[])):
        await _after_import(repo, req, result, json.loads(req.affected_patterns))
    return result


async def _revisions(repo: Neo4jRepository, entry: str) -> list[dict[str, Any]]:
    return await repo.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
        "OPTIONAL MATCH (r)-[a:ANCHORED_IN]->(b:Branch) "
        "WITH r, collect(b.name) AS lines, collect(a.incarnation) AS incarnations "
        "RETURN r.fqn AS fqn, r.revision AS revision, r.title AS title, r.content AS content, "
        "r.content_hash AS content_hash, r.based_on AS based_on, r.tombstone AS tombstone, "
        "r.author_ids AS author_ids, r.tags AS tags, r.project_id AS project_id, lines, incarnations, "
        "r.provenance_files AS provenance_files ORDER BY r.revision",
        fqn=entry,
    )


class TestANewEntryGetsItsRevisions:
    async def test_every_revision_of_the_bundle_is_written_in_its_order(self, graph: Neo4jRepository) -> None:
        await _source_entry_with_three_revisions(graph)
        await _branches(graph, TGT, TGT_REPO, ("main", "x", "y"))

        result = await _import(graph, await _request(graph))

        assert result["revisions_written"] == 3
        assert (result["revisions_not_replayed"], result["revisions_unplaced"]) == (0, 0)
        kept, edit, deletion = await _revisions(graph, result["final_fqn"])
        assert [r["fqn"] for r in (kept, edit, deletion)] == [f"{result['final_fqn']}@{n}" for n in (1, 2, 3)]
        assert {r["project_id"] for r in (kept, edit, deletion)} == {TGT}
        assert (kept["content"], kept["tombstone"], json.loads(kept["based_on"])) == ("the first text", "false", [])
        assert (edit["content"], json.loads(edit["tags"]), json.loads(edit["based_on"])) == (
            "the text of x", ["a", "b"], [FIRST],
        )
        assert json.loads(edit["author_ids"]) == [TARGET_USERS["editor@example.test"]]
        assert (deletion["tombstone"], deletion["content"], deletion["content_hash"]) == ("true", "", "")
        assert json.loads(deletion["based_on"]) == [SECOND]

    async def test_each_revision_stands_on_its_own_branches(self, graph: Neo4jRepository) -> None:
        await _source_entry_with_three_revisions(graph)
        await _branches(graph, TGT, TGT_REPO, ("main", "x", "y"))

        result = await _import(graph, await _request(graph))

        assert [(r["lines"], r["incarnations"]) for r in await _revisions(graph, result["final_fqn"])] == [
            (["main"], ["1"]), (["x"], ["1"]), (["y"], ["1"]),
        ]
        head = await graph.query(
            "MATCH (:KnowledgeEntry {fqn: $fqn})-[:ANCHORED_IN]->(b:Branch) RETURN collect(b.name) AS lines",
            fqn=result["final_fqn"],
        )
        assert head[0]["lines"] == ["main"], "the head keeps its own line; the branches' texts are revisions"

    async def test_a_revision_s_hash_is_its_text_s_so_based_on_names_a_text_the_target_holds(
        self, graph: Neo4jRepository,
    ) -> None:
        await _source_entry_with_three_revisions(graph)
        await _branches(graph, TGT, TGT_REPO, ("main", "x", "y"))

        result = await _import(graph, await _request(graph))

        kept, edit, _ = await _revisions(graph, result["final_fqn"])
        assert (kept["content_hash"], edit["content_hash"]) == (FIRST, OF_X)
        assert json.loads(edit["based_on"]) == [kept["content_hash"]]


class TestWhatIsNotWritten:
    async def test_a_revision_on_a_branch_the_target_lacks_is_counted_and_not_written(
        self, graph: Neo4jRepository,
    ) -> None:
        await _source_entry_with_three_revisions(graph)
        await _branches(graph, TGT, TGT_REPO, ("main", "x"))

        result = await _import(graph, await _request(graph))

        assert (result["revisions_written"], result["revisions_unplaced"]) == (2, 1)
        assert [r["lines"] for r in await _revisions(graph, result["final_fqn"])] == [["main"], ["x"]]

    async def test_an_entry_that_already_stood_here_keeps_its_own_texts(self, graph: Neo4jRepository) -> None:
        await _source_entry_with_three_revisions(graph)
        await _branches(graph, TGT, TGT_REPO, ("main", "x", "y"))
        req = await _request(graph)
        first = await _import(graph, req)

        again = await _import(graph, req)

        assert again["was_unchanged"] is True
        assert (again["revisions_written"], again["revisions_not_replayed"]) == (0, 3)
        assert len(await _revisions(graph, first["final_fqn"])) == 3

    async def test_an_entry_without_revisions_reports_nothing_written(self, graph: Neo4jRepository) -> None:
        """The control: an entry the bundle carries without revisions lands as before, with zero counts."""
        await _branches(graph, SRC, SRC_REPO, ("main",))
        async with graph.write_transaction("KnowledgeEntry") as tx:
            await tx.query(
                "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'note', title: 'title', "
                "content: 'the first text', format: 'markdown', tags: '[\"a\"]', content_hash: $first})",
                fqn=ENTRY, pid=SRC, first=FIRST,
            )
        await _branches(graph, TGT, TGT_REPO, ("main",))

        result = await _import(graph, await _request(graph))

        assert (result["revisions_written"], result["revisions_not_replayed"], result["revisions_unplaced"]) == (
            0, 0, 0,
        )
        assert await _revisions(graph, result["final_fqn"]) == []


class TestARevisionCitesItsOwnFiles:
    async def test_the_citation_lands_on_the_revision_and_marks_it(self, graph: Neo4jRepository) -> None:
        await _source_entry_with_three_revisions(graph)
        await _branches(graph, TGT, TGT_REPO, ("main", "x", "y"))
        await graph.upsert_node(
            "File", f"{TGT}::file/{CITED_FILE}", {"project_id": TGT, "path": CITED_FILE, "name": "service.py"},
        )

        result = await _import(graph, await _request(graph))

        _, edit, _ = await _revisions(graph, result["final_fqn"])
        assert json.loads(edit["provenance_files"]) == [CITED_FILE]
        touched = await graph.query(
            "MATCH (:KnowledgeEntry {fqn: $fqn})-[t:TOUCHED]->(f:File) RETURN f.path AS path, t.texts AS texts",
            fqn=result["final_fqn"],
        )
        assert touched == [{"path": CITED_FILE, "texts": [edit["fqn"]]}]
