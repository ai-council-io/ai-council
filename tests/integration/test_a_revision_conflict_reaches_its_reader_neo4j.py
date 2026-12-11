"""Two branches edit one entry and both are merged: the reader is told, and an edit from both ends it (ADR-233 BR-D5;
BR-4.6a).

The roads under test are the product's own: the edits through ``knowledge.entries.update_knowledge`` from each
branch's line, the read by address through ``knowledge.reads.get_knowledge`` — what ``get_knowledge`` over MCP is
answered from — and the renderer an agent reads, ``mcp_server.tools.knowledge_tool._format_knowledge_entry``. The
branch graph, forks, merges and points come from a real git history swept and settled by the sweep's own passes.
Edits are revisions.

Each case is on an input where the old code answers differently:

- the read by address names the text it chose and the rival it conflicts with (the old read named neither, so the
  reader could not tell a disputed text from a settled one);
- the agent's renderer prints the conflict above the body;
- an edit from a line that sees the conflict is based on both texts and ends it (the old edit was based on the text
  the writer was shown alone, and the conflict stood after it);
- control: a branch that edited the text the other merge produced is not in conflict, and no marker is printed.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from mcp_server.tools.knowledge_tool import _format_knowledge_entry  # noqa: PLC2701 — the renderer an agent reads

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _hash,
    _main_with_an_entry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

    from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import _World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str) -> dict[str, Any]:
    result = await update_knowledge(
        graph, PID, entry, content=content, author_ids=[AUTHOR],
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result
    return result


async def _read(graph: Neo4jRepository, entry: str, branch: str) -> dict[str, Any]:
    entry_read = await get_knowledge(graph, PID, entry, line=visibility.ReaderLine(branch=branch, repo_id=REPO))
    assert "error" not in entry_read, entry_read
    return entry_read


async def _revision_of(graph: Neo4jRepository, entry: str, content: str) -> dict[str, Any]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) WHERE r.content = $content "
        "RETURN r.fqn AS fqn, r.content_hash AS hash",
        fqn=entry, content=content,
    )
    assert len(rows) == 1, rows
    return dict(rows[0])


async def _two_branches_edit_and_merge(world: _World, entry: str) -> None:
    """y and z both edit the entry's text on main; z writes first, y is merged first — the later merge wins."""
    await world.cut("y")
    await world.cut("z")
    await _edit(world.graph, entry, "z", "edited on z")
    await _edit(world.graph, entry, "y", "edited on y")
    await world.merge("y")
    await world.merge("z")
    await world.settle()


class TestTheReaderIsTold:
    async def test_the_read_by_address_names_the_text_it_chose_and_its_rival(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)

        read = await _read(graph, entry, "main")
        on_y = await _revision_of(graph, entry, "edited on y")
        on_z = await _revision_of(graph, entry, "edited on z")
        assert read["content"] == "edited on z", "the later merge is the text read"
        assert read.get("revision") == on_z["fqn"], read.get("revision")
        assert read.get("revision_conflict") == on_y["fqn"], read.get("revision_conflict")

    async def test_the_agent_s_renderer_prints_it_above_the_body(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)

        read = await _read(graph, entry, "main")
        rendered = _format_knowledge_entry(entry, read)
        on_y = await _revision_of(graph, entry, "edited on y")
        assert "<revision_conflict" in rendered, rendered
        assert on_y["fqn"] in rendered
        assert rendered.index("<revision_conflict") < rendered.index("edited on z"), "above the body"

    async def test_control_an_edit_of_the_merged_text_is_no_conflict(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """z is cut after y's merge and edits the text y's merge produced: one line of edits, no rival."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await _edit(graph, entry, "y", "edited on y")
        await world.merge("y")
        await world.settle()
        await world.cut("z")
        await _edit(graph, entry, "z", "edited on z, over y's")
        await world.merge("z")
        await world.settle()

        read = await _read(graph, entry, "main")
        assert read["content"] == "edited on z, over y's"
        assert read.get("revision_conflict") == "", read.get("revision_conflict")
        assert "<revision_conflict" not in _format_knowledge_entry(entry, read)


class TestAnEditFromBothEndsIt:
    async def test_an_edit_on_the_target_line_is_based_on_both_and_the_marker_is_gone(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        on_y = await _revision_of(graph, entry, "edited on y")
        on_z = await _revision_of(graph, entry, "edited on z")
        assert (await _read(graph, entry, "main")).get("revision_conflict") == on_y["fqn"], "the input: a conflict"

        await world.main_moves("c-resolve")
        await _edit(graph, entry, "main", "both, reconciled")
        await world.settle()

        read = await _read(graph, entry, "main")
        assert read["content"] == "both, reconciled"
        assert read.get("revision_conflict") == "", read.get("revision_conflict")
        rows = await graph.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.based_on AS on", fqn=entry)
        assert sorted(json.loads(rows[0]["on"])) == sorted([on_y["hash"], on_z["hash"]]), rows

    async def test_an_edit_from_a_branch_cut_after_both_merges_ends_it_when_merged(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        await world.cut("w")
        assert (await _read(graph, entry, "w")).get("revision_conflict"), "the input: w sees the conflict"

        result = await _edit(graph, entry, "w", "reconciled on w")
        on_y = await _revision_of(graph, entry, "edited on y")
        on_z = await _revision_of(graph, entry, "edited on z")
        written = await _revision_of(graph, entry, "reconciled on w")
        assert result.get("revision") == written["fqn"]
        rows = await graph.query("MATCH (r:KnowledgeRevision {fqn: $fqn}) RETURN r.based_on AS on", fqn=written["fqn"])
        assert sorted(json.loads(rows[0]["on"])) == sorted([on_y["hash"], on_z["hash"]]), rows
        assert await _hash(graph, entry) not in json.loads(rows[0]["on"]), "the head's own text was not shown to w"

        await world.merge("w")
        await world.settle()
        read = await _read(graph, entry, "main")
        assert (read["content"], read.get("revision_conflict")) == ("reconciled on w", ""), read
