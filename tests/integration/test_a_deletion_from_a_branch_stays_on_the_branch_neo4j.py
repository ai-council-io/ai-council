"""A deletion of an entry, and its restore, made from a line the entry is not on stay on that line (ADR-233 BR-D4;
BR-4.3c).

The roads under test are the product's own: ``knowledge.lifecycle.delete_knowledge`` and ``restore_knowledge`` with
the writer's line. What each line then reads is the one choice every reader makes (``revision_select``, spliced as
the BR-4.2 test splices it), over a real git history swept and settled by the sweep's own passes. Deletions are
tombstones.

Each case is on an input where the deletion of the head it replaces answers differently:

- a deletion from a branch hides the entry on that branch only (deleting the head, ``main`` would lose it too);
- a restore on the branch brings back the text it deleted, on the branch only, and ``main`` still has the head;
- a second deletion on the branch is the no-op it is;
- the entry a branch's deletion names as covering it is kept on the tombstone, not on the entry every line reads;
- a deletion on the entry's own line is the head's, as before;
- a draft is deleted only from its own line.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge, restore_knowledge

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _content,
    _hash,
    _main_with_an_entry,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


def _from(branch: str) -> visibility.WriterLine:
    return visibility.WriterLine(branch=branch, repo_id=REPO)


async def _delete(graph: Neo4jRepository, entry: str, branch: str, superseded_by: str = "") -> dict:
    return await delete_knowledge(
        graph, PID, entry, caller_user_id=AUTHOR, superseded_by=superseded_by, writer=_from(branch),
    )


async def _restore(graph: Neo4jRepository, entry: str, branch: str) -> dict:
    return await restore_knowledge(graph, PID, entry, caller_user_id=AUTHOR, writer=_from(branch))


async def _head(graph: Neo4jRepository, entry: str) -> dict:
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.content AS content, k.deleted_at AS deleted_at, "
        "k.merged_into AS merged_into",
        fqn=entry,
    )
    return dict(rows[0])


async def _revisions(graph: Neo4jRepository, entry: str) -> list[dict]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
        "RETURN r.fqn AS fqn, r.content AS content, r.content_hash AS hash, r.tombstone AS tombstone, "
        "r.based_on AS based_on, r.merged_into AS merged_into, [(r)-[:ANCHORED_IN]->(b:Branch) | b.name] AS lines "
        "ORDER BY r.revision",
        fqn=entry,
    )
    return [dict(row) for row in rows]


class TestADeletionFromABranch:
    async def test_hides_the_entry_on_that_branch_only(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")

        result = await _delete(graph, entry, "x")
        await world.settle()

        assert result.get("deleted") is True and str(result.get("revision", "")).startswith(f"{entry}@"), result
        assert result.get("title") == "the entry", "the receipt names what was deleted"
        assert await _content(graph, entry, "x") is None
        assert await _content(graph, entry, "main") == _ORIGINAL
        assert (await _head(graph, entry))["deleted_at"] is None, "the head is every line's: it is not touched"
        tomb = (await _revisions(graph, entry))[-1]
        assert (tomb["tombstone"], tomb["lines"], json.loads(tomb["based_on"])) == ("true", ["x"], [before])

    async def test_a_second_deletion_there_is_the_no_op_it_is(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        first = await _delete(graph, entry, "x")

        again = await _delete(graph, entry, "x")

        assert again.get("deleted") is False and again.get("already_deleted") is True, again
        assert again.get("revision") == first["revision"], "it names the deletion the line already has"
        assert len(await _revisions(graph, entry)) == 1

    async def test_the_entry_it_names_as_covering_it_is_kept_on_its_tombstone(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        successor = await _write(graph, "the better entry", "says it better")
        await world.cut("x")

        result = await _delete(graph, entry, "x", superseded_by=successor)

        assert (result.get("merged_into"), result.get("merged_into_title")) == (successor, "the better entry")
        assert (await _revisions(graph, entry))[-1]["merged_into"] == successor
        assert (await _head(graph, entry))["merged_into"] is None, "main was not told the entry is covered"

    async def test_a_restore_on_the_branch_brings_back_the_text_it_deleted(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await _delete(graph, entry, "x")
        await world.settle()

        result = await _restore(graph, entry, "x")
        await world.settle()

        assert result.get("restored") is True and result.get("content") == _ORIGINAL, result
        assert str(result.get("revision", "")).startswith(f"{entry}@"), result
        assert await _content(graph, entry, "x") == _ORIGINAL
        restored = (await _revisions(graph, entry))[-1]
        assert (restored["tombstone"], restored["hash"], restored["lines"]) == ("false", before, ["x"])
        assert (await _restore(graph, entry, "x")).get("already_live") is True, "a live entry has nothing to bring back"

    async def test_a_restore_brings_back_the_branch_s_own_text(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The text a deletion is made over is the line's — here its own edit — not the head."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")

        edited = await update_knowledge(
            graph, PID, entry, content="edited on x", author_ids=[AUTHOR], writer=_from("x"),
        )
        await world.settle()
        await _delete(graph, entry, "x")
        await world.settle()

        await _restore(graph, entry, "x")
        await world.settle()

        assert await _content(graph, entry, "x") == "edited on x"
        assert (await _revisions(graph, entry))[-1]["hash"] == edited["content_hash"]

    async def test_an_edit_there_afterwards_is_refused_until_it_is_restored(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The line's choice is a deletion — a map, not nothing — and an edit over it would bring the entry back
        unasked."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _delete(graph, entry, "x")
        await world.settle()

        refused = await update_knowledge(graph, PID, entry, content="over it", author_ids=[AUTHOR], writer=_from("x"))

        assert refused.get("precondition") == "deleted", refused
        assert await _content(graph, entry, "x") is None

    async def test_main_keeps_its_text_whatever_the_branch_did(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control on main: the head is untouched by everything the branch did."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _delete(graph, entry, "x")
        await _restore(graph, entry, "x")
        await world.settle()

        assert await _content(graph, entry, "main") == _ORIGINAL
        assert (await _head(graph, entry))["deleted_at"] is None


class TestADeletionOnTheEntrysOwnLine:
    async def test_is_the_head_s_and_every_line_loses_the_entry(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")

        result = await _delete(graph, entry, "main")

        assert result.get("deleted") is True and "revision" not in result, result
        assert (await _head(graph, entry))["deleted_at"] is not None
        assert await _revisions(graph, entry) == []

        restored = await _restore(graph, entry, "x")
        assert restored.get("restored") is True and "revision" not in restored, "the head's deletion is undone whole"
        assert (await _head(graph, entry))["deleted_at"] is None


class TestADraft:
    async def test_is_deleted_only_from_its_own_line(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        draft = await create_knowledge(
            graph, PID, "note", "a draft", "draft text", author_ids=[AUTHOR], is_draft=True, draft_owner_id=AUTHOR,
            anchors=[reader_world.BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
        )
        await world.settle()
        await world.cut("x")

        refused = await _delete(graph, str(draft["fqn"]), "x")

        assert refused.get("precondition") == "draft_of_another_line", refused
        assert await _revisions(graph, str(draft["fqn"])) == []
