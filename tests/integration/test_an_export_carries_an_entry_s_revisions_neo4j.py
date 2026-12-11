"""An export carries an entry's revisions, each with its own lines (ADR-233, BR-D4; format 1.4, BR-4.3d-1).

The path under test runs on a real Neo4j: the domain's projection (``export_subgraph.fetch_subgraph``), the
shared decoder that reads the RPC's answer (``fetch_export_subgraph``), the export policy, the envelope, the
parser and the repository-name translation. What must hold, each on an input where the old path answers
differently:

- every revision of an entry travels — a copy of the head's former text, a branch's edit, a deletion on a line
  — each with its number, text, ``based_on``, tombstone flag, authors and its OWN anchors (the old projection
  carried none of them);
- the head's ``based_on`` travels (it was source-local);
- the user export leaves behind a revision that stands only on work in flight, and says how many; the backup
  keeps every one;
- a revision's cited files are translated like the entry's when the target's repository has another name;
- the bundle counts its revisions, and a bundle whose count disagrees is refused.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD
from ai_council_shared.export import (
    ExportSource,
    InvalidBundleError,
    RepositoryMapping,
    SubgraphExportResult,
    build_export_envelope,
    fetch_export_subgraph,
    parse_bundle,
    translate_bundle,
)
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.domain.export_subgraph import fetch_subgraph
from graph_service.domain.knowledge.revisions import HeadText, LineText, RevisionAnchor, write_revision
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from rag_service.export_policy import DROPPED_UNLANDED_REVISION, ExportPolicy, apply_export_policy

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "77777777-7777-7777-7777-777777777777"
REPO = "88888888-8888-8888-8888-888888888888"
ENTRY = f"{PID}::knowledge/note/k"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
EDITOR = "aaaaaaaa-0000-0000-0000-000000000002"
EMAILS = {AUTHOR: "author@example.test", EDITOR: "editor@example.test"}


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


def _on(branch: str) -> RevisionAnchor:
    return RevisionAnchor(branch_fqn=branch_fqn(PID, REPO, branch), properties={"anchor_state": "pending"})


async def _entry_with_three_revisions(repo: Neo4jRepository) -> None:
    """``k`` on ``main``, its former text kept as revision 1 on ``main``, an edit of ``x`` as revision 2 citing
    the head's file, and a deletion on ``y`` as revision 3. ``x`` and ``y`` have not landed."""
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", tip_sha="m1", is_default=True, tip_move=TIP_MOVE_FORWARD),
            BranchSpec(name="x", tip_sha="x1", tip_move=TIP_MOVE_FORWARD),
            BranchSpec(name="y", tip_sha="y1", tip_move=TIP_MOVE_FORWARD),
        ],
    )
    async with repo.write_transaction("KnowledgeEntry") as tx:
        await tx.query(
            "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'note', title: 'title', "
            "content: 'the first text', format: 'markdown', tags: '[\"a\"]', content_hash: 'h1', "
            "author_ids: $authors, created_at: '2026-12-01T00:00:00+00:00', updated_at: '2026-12-01T00:00:00+00:00', "
            "provenance_source: 'session', provenance_files: '[\"proj/app/service.py\"]', provenance_basis: 'cited'})",
            fqn=ENTRY, pid=PID, authors=json.dumps([AUTHOR]),
        )
    outcome = await anchor_entry(
        repo, project_id=PID, entry_fqn=ENTRY, anchors=[BranchAnchor(repo_id=REPO, branch="main")],
    )
    assert outcome.written == 1, outcome
    assert await write_revision(repo, project_id=PID, entry_fqn=ENTRY, source=HeadText("h1"))
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.content = 'the second text', k.content_hash = 'h2', "
        "k.based_on = '[\"h1\"]'",
        fqn=ENTRY,
    )
    assert await write_revision(
        repo, project_id=PID, entry_fqn=ENTRY,
        source=LineText(
            anchors=(_on("x"),), based_on=("h1",), title="title", content="the text of x", fmt="markdown",
            tags=("a", "b"), content_hash="hx", author_ids=(EDITOR,), cited_from="",
        ),
    )
    assert await write_revision(
        repo, project_id=PID, entry_fqn=ENTRY,
        source=LineText(anchors=(_on("y"),), based_on=("h2",), author_ids=(EDITOR,), tombstone=True),
    )


class _Stub:
    """The graph-service stub as the shared decoder calls it, answering with the domain's own projection."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def export_subgraph(self, _request: object) -> object:
        return type("Reply", (), {"json_payload": json.dumps(self._payload)})()


async def _snapshot(repo: Neo4jRepository) -> SubgraphExportResult:
    payload = await fetch_subgraph(repo, PID, all_drafts=True)
    return await fetch_export_subgraph(PID, _Stub(payload), all_drafts=True)  # type: ignore[arg-type]


def _bundle(subgraph: SubgraphExportResult) -> bytes:
    return build_export_envelope(
        source=ExportSource(project_id=PID, project_name="p", canonical_url="https://example.test/p", repositories=()),
        exporter_mode="user_export", exporter_version="test", exported_at=datetime(2026, 12, 7, tzinfo=UTC),
        conventions=subgraph.conventions, knowledge_entries=subgraph.knowledge_entries,
        author_resolver=lambda ids: {i: EMAILS[i] for i in ids if i in EMAILS},
    )


class TestTheProjectionCarriesTheRevisions:
    async def test_every_revision_travels_with_its_own_lines(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)

        (entry,) = (await fetch_subgraph(graph, PID, all_drafts=True))["knowledge_entries"]

        revisions = entry["revisions"]
        assert [r["revision"] for r in revisions] == ["1", "2", "3"]
        kept, edit, deletion = revisions
        assert (kept["content"], kept["tombstone"], [b["name"] for b in kept["branches"]]) == (
            "the first text", "false", ["main"],
        )
        assert (edit["content"], json.loads(edit["based_on"]), json.loads(edit["author_ids"])) == (
            "the text of x", ["h1"], [EDITOR],
        )
        assert [b["name"] for b in edit["branches"]] == ["x"]
        assert json.loads(edit["provenance_files"]) == ["proj/app/service.py"], "the edit keeps the head's citation"
        assert (deletion["tombstone"], deletion["content"], [b["name"] for b in deletion["branches"]]) == (
            "true", "", ["y"],
        )
        assert json.loads(entry["based_on"]) == ["h1"]

    async def test_an_entry_without_revisions_carries_an_empty_list(self, graph: Neo4jRepository) -> None:
        await sync_branches(
            graph, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="m1", is_default=True, tip_move=TIP_MOVE_FORWARD)],
        )
        async with graph.write_transaction("KnowledgeEntry") as tx:
            await tx.query(
                "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'note', title: 't', "
                "content: 'c', content_hash: 'h'})",
                fqn=ENTRY, pid=PID,
            )

        (entry,) = (await fetch_subgraph(graph, PID, all_drafts=True))["knowledge_entries"]

        assert entry["revisions"] == []


class TestTheBundleCarriesTheRevisions:
    async def test_the_revisions_survive_the_envelope_and_the_parser(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)

        bundle = parse_bundle(_bundle(await _snapshot(graph)))

        assert bundle.format_version == "1.4"
        assert bundle.exported_count["knowledge_revisions"] == 3
        (entry,) = bundle.knowledge_entries
        assert entry.based_on == ["h1"]
        kept, edit, deletion = entry.revisions
        assert (kept.revision, kept.content, kept.tombstone) == ("1", "the first text", False)
        assert (edit.content, edit.based_on, edit.tags, edit.author_emails) == (
            "the text of x", ["h1"], ["a", "b"], ["editor@example.test"],
        )
        assert [a.name for a in edit.branch_anchors] == ["x"]
        assert edit.provenance_files == ["proj/app/service.py"]
        assert (deletion.tombstone, deletion.content, [a.name for a in deletion.branch_anchors]) == (True, "", ["y"])

    async def test_an_editor_known_only_by_a_revision_is_resolved(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)

        bundle = parse_bundle(_bundle(await _snapshot(graph)))

        assert {a.email for a in bundle.authors} == {"author@example.test", "editor@example.test"}

    async def test_a_bundle_that_lost_a_revision_is_refused(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)
        raw = json.loads(_bundle(await _snapshot(graph)))
        raw["knowledge_entries"][0]["revisions"].pop()

        with pytest.raises(InvalidBundleError, match="knowledge_revisions"):
            parse_bundle(json.dumps(raw).encode())

    async def test_a_revision_s_cited_files_follow_a_renamed_repository(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)
        bundle = parse_bundle(_bundle(await _snapshot(graph)))

        translated = translate_bundle(bundle, RepositoryMapping(renames={"proj": "renamed"}))

        edit = translated.bundle.knowledge_entries[0].revisions[1]
        assert "renamed/app/service.py" in edit.provenance_files, edit.provenance_files


class TestThePolicyJudgesEachRevision:
    async def test_the_user_export_leaves_work_in_flight_behind_and_counts_it(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)

        outcome = apply_export_policy(await _snapshot(graph), ExportPolicy.USER_EXPORT)

        (entry,) = outcome.subgraph.knowledge_entries
        assert [r.revision for r in entry.revisions] == ["1"]
        assert outcome.dropped == {DROPPED_UNLANDED_REVISION: 2}

    async def test_the_backup_keeps_every_revision(self, graph: Neo4jRepository) -> None:
        await _entry_with_three_revisions(graph)

        outcome = apply_export_policy(await _snapshot(graph), ExportPolicy.RAW_SNAPSHOT)

        (entry,) = outcome.subgraph.knowledge_entries
        assert [r.revision for r in entry.revisions] == ["1", "2", "3"]
        assert outcome.dropped == {}
