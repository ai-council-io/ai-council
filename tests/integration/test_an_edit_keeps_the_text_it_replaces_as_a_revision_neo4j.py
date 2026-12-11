"""A revision keeps one line's text of an entry, on that line's anchor (ADR-233, BR-D3, BR-D4; BR-4.1).

The writer under test is ``graph_service.domain.knowledge.revisions.write_revision``, the one function that
records a revision. What must hold, each on an input where a wrong writer answers differently:

- the head's text recorded before an edit on its own line keeps the head's PRIOR point, after the head's
  own anchor has moved to a later observation (a writer that re-reads the head's anchor at read time, or
  writes a fresh point, answers with the later one);
- a head that moved since the caller read it is not copied, and the counter does not move;
- a line's revision stands on the branches named, with the anchor properties given, and its ``based_on``;
- a tombstone carries no text;
- a branch that is not in the graph leaves nothing at all — no node, no counter step;
- revisions written at once get distinct numbers (a count-based number collides here);
- no reader moves: the entry still reads back with the head's text.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD
from graph_service.domain.anchor_points import NO_READING_GRACE, settle_anchor_points
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.domain.knowledge.queries import ENTRY_HEAD_CYPHER, ENTRY_HEAD_PARAMS
from graph_service.domain.knowledge.revisions import (
    HeadText,
    LineText,
    RevisionAnchor,
    RevisionNotWrittenError,
    revision_fqn,
    write_revision,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "55555555-5555-5555-5555-555555555555"
REPO = "66666666-6666-6666-6666-666666666666"
ENTRY = f"{PID}::knowledge/note/k"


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


async def _sweep(repo: Neo4jRepository, main: str, **feat: str) -> None:
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=TIP_MOVE_FORWARD),
            *(BranchSpec(name=name, tip_sha=sha, tip_move=TIP_MOVE_FORWARD) for name, sha in feat.items()),
        ],
    )


async def _settle(repo: Neo4jRepository) -> None:
    await settle_anchor_points(
        repo, project_id=PID, repo_id=REPO, now=datetime.now(UTC) + NO_READING_GRACE + timedelta(minutes=1),
    )


async def _entry_on_main(repo: Neo4jRepository) -> None:
    """The entry ``k`` on ``main``, written while the line was at its first observation, its point settled."""
    async with repo.write_transaction("KnowledgeEntry") as tx:
        await tx.query(
            "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'note', title: 'old title', "
            "content: 'old body', format: 'markdown', tags: '[\"a\"]', content_hash: 'h-old', "
            "author_ids: '[\"u1\"]'})",
            fqn=ENTRY, pid=PID,
        )
    outcome = await anchor_entry(
        repo, project_id=PID, entry_fqn=ENTRY, anchors=[BranchAnchor(repo_id=REPO, branch="main")],
    )
    assert outcome.written == 1, outcome
    await _settle(repo)


async def _anchor_of(repo: Neo4jRepository, fqn: str, branch: str = "main") -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (n:Entity {fqn: $n})-[a:ANCHORED_IN]->(:Branch {fqn: $b}) RETURN properties(a) AS a",
        n=fqn, b=branch_fqn(PID, REPO, branch),
    )
    assert len(rows) == 1, rows
    return dict(rows[0]["a"])


async def _revision(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (r:KnowledgeRevision {fqn: $fqn})-[:REVISION_OF]->(k:KnowledgeEntry) "
        "RETURN properties(r) AS r, k.fqn AS entry, labels(r) AS labels",
        fqn=fqn,
    )
    assert len(rows) == 1, rows
    return {**dict(rows[0]["r"]), "_entry": rows[0]["entry"], "_labels": set(rows[0]["labels"])}


async def _revision_count(repo: Neo4jRepository) -> tuple[int, Any]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) OPTIONAL MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(k) "
        "RETURN count(r) AS revisions, k.revision_seq AS seq",
        fqn=ENTRY,
    )
    return int(rows[0]["revisions"]), rows[0]["seq"]


def _on(branch: str, **properties: Any) -> RevisionAnchor:
    return RevisionAnchor(branch_fqn=branch_fqn(PID, REPO, branch), properties=properties)


class TestTheHeadsTextKeepsItsPoint:
    async def test_the_text_an_edit_replaces_stays_on_the_point_it_had(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _entry_on_main(graph)
        before = await _anchor_of(graph, ENTRY)
        assert (before.get("point_seq"), before.get("point_sha")) == (1, "m1"), before

        recorded = await write_revision(graph, project_id=PID, entry_fqn=ENTRY, source=HeadText("h-old"))

        assert recorded is not None
        assert (recorded.fqn, recorded.revision, recorded.anchored) == (revision_fqn(ENTRY, 1), 1, 1)
        # The edit takes the head, and the head's anchor moves to the observation of the edit.
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.title = 'new title', k.content = 'new body', "
            "k.content_hash = 'h-new'",
            fqn=ENTRY,
        )
        await _sweep(graph, "m2")
        await anchor_entry(graph, project_id=PID, entry_fqn=ENTRY, anchors=[BranchAnchor(repo_id=REPO, branch="main")])
        await _settle(graph)
        assert (await _anchor_of(graph, ENTRY)).get("point_seq") == 2

        revision = await _revision(graph, recorded.fqn)
        assert revision["_entry"] == ENTRY
        assert {"KnowledgeRevision", "Entity", "BaseEntity"} <= revision["_labels"]
        assert (revision["title"], revision["content"], revision["content_hash"]) == ("old title", "old body", "h-old")
        assert (revision["format"], json.loads(revision["tags"]), json.loads(revision["author_ids"])) == (
            "markdown", ["a"], ["u1"],
        )
        assert (revision["entry_fqn"], revision["project_id"], revision["revision"]) == (ENTRY, PID, 1)
        assert revision["tombstone"] == "false"
        assert json.loads(revision["based_on"]) == []
        assert await _anchor_of(graph, recorded.fqn) == before, "the revision keeps the head's prior anchor whole"

    async def test_a_head_that_moved_since_it_was_read_is_not_copied(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _entry_on_main(graph)

        recorded = await write_revision(graph, project_id=PID, entry_fqn=ENTRY, source=HeadText("h-someone-else"))

        assert recorded is None
        assert await _revision_count(graph) == (0, None)

    async def test_an_entry_of_another_project_is_not_found(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _entry_on_main(graph)

        recorded = await write_revision(
            graph, project_id="77777777-7777-7777-7777-777777777777", entry_fqn=ENTRY, source=HeadText("h-old"),
        )

        assert recorded is None
        assert await _revision_count(graph) == (0, None)


class TestALinesText:
    async def test_a_branch_s_text_stands_on_the_branch_with_what_it_was_edited_from(
        self, graph: Neo4jRepository,
    ) -> None:
        await _sweep(graph, "m1", feat="f1")
        await _entry_on_main(graph)
        head_anchor = await _anchor_of(graph, ENTRY)

        recorded = await write_revision(
            graph, project_id=PID, entry_fqn=ENTRY,
            source=LineText(
                anchors=(_on("feat", anchor_state="pending", task_id="", written_seq=1, incarnation="1"),),
                based_on=("h-old",), title="branch title", content="branch body", fmt="markdown",
                tags=("a", "b"), content_hash="h-branch", author_ids=("u2",),
            ),
        )

        assert recorded is not None
        assert (recorded.revision, recorded.anchored) == (1, 1)
        revision = await _revision(graph, recorded.fqn)
        assert (revision["title"], revision["content"], revision["content_hash"]) == (
            "branch title", "branch body", "h-branch",
        )
        assert json.loads(revision["based_on"]) == ["h-old"]
        assert json.loads(revision["tags"]) == ["a", "b"]
        assert revision["tombstone"] == "false"
        assert await _anchor_of(graph, recorded.fqn, "feat") == {
            "anchor_state": "pending", "task_id": "", "written_seq": 1, "incarnation": "1",
        }
        rows = await graph.query(
            "MATCH (:KnowledgeRevision {fqn: $fqn})-[:ANCHORED_IN]->(b:Branch) RETURN collect(b.name) AS lines",
            fqn=recorded.fqn,
        )
        assert rows[0]["lines"] == ["feat"], "a line's revision stands on the line named and nowhere else"
        assert await _anchor_of(graph, ENTRY) == head_anchor, "the head's own anchor is not touched"

    async def test_a_tombstone_carries_no_text(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", feat="f1")
        await _entry_on_main(graph)

        recorded = await write_revision(
            graph, project_id=PID, entry_fqn=ENTRY,
            source=LineText(anchors=(_on("feat", anchor_state="pending"),), based_on=("h-old",), tombstone=True),
        )

        assert recorded is not None
        revision = await _revision(graph, recorded.fqn)
        assert revision["tombstone"] == "true"
        assert (revision["title"], revision["content"], revision["content_hash"]) == ("", "", "")

    async def test_a_tombstone_with_text_is_refused_before_the_store(self, graph: Neo4jRepository) -> None:
        with pytest.raises(ValueError, match="no text"):
            await write_revision(
                graph, project_id=PID, entry_fqn=ENTRY,
                source=LineText(anchors=(_on("feat"),), based_on=(), content="x", tombstone=True),
            )

    async def test_a_line_s_text_with_no_branch_is_refused(self, graph: Neo4jRepository) -> None:
        with pytest.raises(ValueError, match="every reader sees"):
            await write_revision(
                graph, project_id=PID, entry_fqn=ENTRY, source=LineText(anchors=(), based_on=(), content="x"),
            )

    async def test_a_branch_not_in_the_graph_leaves_nothing(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", feat="f1")
        await _entry_on_main(graph)

        with pytest.raises(RevisionNotWrittenError, match="1 of the 2 branches"):
            await write_revision(
                graph, project_id=PID, entry_fqn=ENTRY,
                source=LineText(
                    anchors=(_on("feat", anchor_state="pending"), _on("ghost", anchor_state="pending")),
                    based_on=("h-old",), content="branch body", content_hash="h-branch",
                ),
            )

        assert await _revision_count(graph) == (0, None), "neither the node nor the counter step survives"


class TestNumbering:
    async def test_revisions_written_at_once_get_distinct_numbers(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", feat="f1")
        await _entry_on_main(graph)
        writes = 12

        recorded = await asyncio.gather(*(
            write_revision(
                graph, project_id=PID, entry_fqn=ENTRY,
                source=LineText(
                    anchors=(_on("feat", anchor_state="pending"),), based_on=("h-old",),
                    content=f"body {i}", content_hash=f"h-{i}",
                ),
            )
            for i in range(writes)
        ))

        numbers = sorted(r.revision for r in recorded if r is not None)
        assert numbers == list(range(1, writes + 1))
        assert await _revision_count(graph) == (writes, writes)

    async def test_numbers_continue_across_both_sources(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", feat="f1")
        await _entry_on_main(graph)

        first = await write_revision(graph, project_id=PID, entry_fqn=ENTRY, source=HeadText("h-old"))
        second = await write_revision(
            graph, project_id=PID, entry_fqn=ENTRY,
            source=LineText(anchors=(_on("feat"),), based_on=("h-old",), content="b", content_hash="h-b"),
        )

        assert first is not None
        assert second is not None
        assert (first.fqn, second.fqn) == (revision_fqn(ENTRY, 1), revision_fqn(ENTRY, 2))


class TestTheStore:
    async def test_revisions_are_found_by_address_and_by_entry_through_an_index(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _entry_on_main(graph)
        await write_revision(graph, project_id=PID, entry_fqn=ENTRY, source=HeadText("h-old"))

        rows = await graph.query(
            "SHOW INDEXES YIELD labelsOrTypes, properties WHERE 'KnowledgeRevision' IN labelsOrTypes "
            "RETURN collect(properties) AS indexed",
        )
        indexed = {tuple(p) for p in rows[0]["indexed"]}
        assert {("fqn",), ("entry_fqn",)} <= indexed, indexed

    async def test_no_reader_moves_the_entry_reads_back_with_the_heads_text(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", feat="f1")
        await _entry_on_main(graph)
        await write_revision(
            graph, project_id=PID, entry_fqn=ENTRY,
            source=LineText(anchors=(_on("feat"),), based_on=("h-old",), title="branch title",
                            content="branch body", content_hash="h-branch"),
        )

        rows = await graph.query(ENTRY_HEAD_CYPHER, fqn=ENTRY, pid=PID, uid="", **ENTRY_HEAD_PARAMS)

        assert len(rows) == 1
        assert (rows[0]["title"], rows[0]["content"], rows[0]["content_hash"]) == ("old title", "old body", "h-old")
