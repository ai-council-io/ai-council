"""A move, an approval and an archive of an entry keep to the line the writer is on (ADR-233 BR-D4; BR-4.3c-2a).

The roads under test are the product's own: ``knowledge.lifecycle.move_knowledge`` (ADR-116),
``knowledge.draft_entries.approve_knowledge`` and ``knowledge.archive.archive_knowledge`` / ``unarchive_knowledge``
with the writer's line. What each line then reads is the one choice every reader makes (``revision_select``, as the
BR-4.2 test splices it), over a real git history swept and settled by the sweep's own passes. Edits are revisions.

Each case is on an input where the road that changes the head alone answers differently:

- a move takes the revisions of the head's lines with the head: left behind, the line the entry left would go on
  reading the text the head had there before its edit;
- a revision another line wrote stays on that line through the move (the control);
- an approval publishes a draft for every line it is on, so it is made from the draft's own line only;
- an archive, and its undoing, stop or restore delivery on every line the entry is on, so they are made from the
  entry's own line only — from another line they are refused, and the head is left as it was.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.archive import archive_knowledge, unarchive_knowledge
from graph_service.domain.knowledge.draft_entries import approve_knowledge
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.lifecycle import MoveAsk, move_knowledge

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _content,
    _main_with_an_entry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


def _from(branch: str) -> visibility.WriterLine:
    return visibility.WriterLine(branch=branch, repo_id=REPO)


async def _move(graph: Neo4jRepository, entry: str, branch: str) -> dict:
    return await move_knowledge(graph, PID, entry, MoveAsk(
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="")],
        caller_user_id=AUTHOR, caller_may_move_any=True,
    ))


async def _revision_lines(graph: Neo4jRepository, entry: str) -> list[tuple[str, list[str]]]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
        "RETURN r.content AS content, [(r)-[:ANCHORED_IN]->(b:Branch) | b.name] AS lines ORDER BY r.revision",
        fqn=entry,
    )
    return [(str(row["content"]), sorted(row["lines"])) for row in rows]


async def _head(graph: Neo4jRepository, entry: str) -> dict:
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.is_draft AS is_draft, k.archived_at AS archived_at",
        fqn=entry,
    )
    return dict(rows[0])


async def _draft_on_main(graph: Neo4jRepository) -> str:
    draft = await create_knowledge(
        graph, PID, "note", "a draft", "draft text", author_ids=[AUTHOR], is_draft=True, draft_owner_id=AUTHOR,
        anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
    )
    return str(draft["fqn"])


class TestAMove:
    async def test_takes_the_revisions_of_the_head_s_line_with_the_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Edited on main, the head keeps its earlier text as a revision of main; moved to ``x``, main must lose the
        entry whole — a copy left behind would go on reading as main's text."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await update_knowledge(graph, PID, entry, content="edited on main", author_ids=[AUTHOR], writer=_from("main"))
        await world.settle()
        await world.cut("x")

        moved = await _move(graph, entry, "x")
        await world.settle()

        assert moved.get("moved") is True and moved.get("anchored_branches") == ["x"], moved
        assert await _content(graph, entry, "main") is None, "main still reads a text the move left behind"
        assert await _content(graph, entry, "x") == "edited on main", "the moved head is the line's text"
        assert await _revision_lines(graph, entry) == [(_ORIGINAL, ["x"])]

    async def test_leaves_a_revision_another_line_wrote_on_that_line(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control: a revision of another line is not the head's to take."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await update_knowledge(graph, PID, entry, content="edited on y", author_ids=[AUTHOR], writer=_from("y"))
        await world.cut("x")

        await _move(graph, entry, "x")
        await world.settle()

        assert await _revision_lines(graph, entry) == [("edited on y", ["y"])]
        assert await _content(graph, entry, "y") == "edited on y"
        assert await _content(graph, entry, "x") == _ORIGINAL


class TestAnApproval:
    async def test_is_made_from_the_draft_s_own_line_only(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        draft = await _draft_on_main(graph)
        await world.settle()
        await world.cut("x")

        refused = await approve_knowledge(graph, PID, draft, caller_user_id=AUTHOR, writer=_from("x"))
        assert refused.get("precondition") == "draft_of_another_line", refused
        assert (await _head(graph, draft))["is_draft"] == "true", "the draft was published from another line"

        approved = await approve_knowledge(graph, PID, draft, caller_user_id=AUTHOR, writer=_from("main"))
        assert approved.get("approved") is True, approved


class TestAnArchive:
    async def test_from_another_line_is_refused_and_the_entry_stays_delivered(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")

        refused = await archive_knowledge(graph, PID, entry, caller_user_id=AUTHOR, writer=_from("x"))

        assert refused.get("precondition") == "not_on_your_branch", refused
        assert "delete" in refused["error"], "the refusal names what a branch can do instead"
        assert (await _head(graph, entry))["archived_at"] is None

    async def test_on_its_own_line_archives_and_its_undoing_there_too(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")

        archived = await archive_knowledge(graph, PID, entry, caller_user_id=AUTHOR, writer=_from("main"))
        assert archived.get("archived") is True, archived

        refused = await unarchive_knowledge(graph, PID, entry, caller_user_id=AUTHOR, writer=_from("x"))
        assert refused.get("precondition") == "not_on_your_branch", refused
        assert (await _head(graph, entry))["archived_at"] is not None, "another line brought the entry back"

        undone = await unarchive_knowledge(graph, PID, entry, caller_user_id=AUTHOR, writer=_from("main"))
        assert undone.get("unarchived") is True, undone


async def test_the_line_is_what_refuses(
    graph: Neo4jRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the refusals above: with no view of the writer's line (the road before BR-4.3c-2a) the same
    calls change the head."""
    world, entry = await _main_with_an_entry(tmp_path, graph)
    draft = await _draft_on_main(graph)
    await world.cut("x")

    async def _no_view(*_args: object) -> None:
        return None

    monkeypatch.setattr(line_edits, "line_view", _no_view)

    assert (await archive_knowledge(graph, PID, entry, caller_user_id=AUTHOR, writer=_from("x"))).get("archived")
    assert (await approve_knowledge(graph, PID, draft, caller_user_id=AUTHOR, writer=_from("x"))).get("approved")
