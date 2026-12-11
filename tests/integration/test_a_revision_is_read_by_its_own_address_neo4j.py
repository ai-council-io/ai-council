"""A revision is read by its own address, ``<entry>@<n>``, from a line that sees it (ADR-233 BR-D5; BR-4.6b-1).

The conflict marker names the rival text by its address (BR-4.6a): a reader told "another branch's text conflicts
with this one" must be able to read that text, and so must the review that weighs the two (BR-4.6b). The road under
test is the product's own: ``knowledge.reads.get_knowledge``, which ``get_knowledge`` over MCP is answered from, and
the renderer an agent reads. The edits are real ``update_knowledge`` calls from each branch's line, and the branch
graph, forks, merges and points come from a real git history swept and settled by the sweep's own passes. Edits are
revisions.

Each case is on an input where the old code answers differently — it found no entry by a revision's address at all:

- the rival a conflict names is read by that address, with its own text, and said to be one revision of the entry;
- a revision of a branch not merged is not read from main — a branch's edit stays on its branch until merged — while
  its own branch reads it (the control: the address is right, the line decides);
- a deletion made on a branch reads, by its address, as the entry deleted there, with the text it was made over.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from mcp_server.tools.knowledge_tool import _format_knowledge_entry  # noqa: PLC2701 — the renderer an agent reads

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _main_with_an_entry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str) -> None:
    result = await update_knowledge(
        graph, PID, entry, content=content, author_ids=[AUTHOR],
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result


async def _read(graph: Neo4jRepository, address: str, branch: str) -> dict[str, Any]:
    return await get_knowledge(graph, PID, address, line=visibility.ReaderLine(branch=branch, repo_id=REPO))


async def _revision_of(graph: Neo4jRepository, entry: str, content: str) -> str:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) WHERE r.content = $content "
        "RETURN r.fqn AS fqn",
        fqn=entry, content=content,
    )
    assert len(rows) == 1, rows
    return str(rows[0]["fqn"])


class TestTheRivalIsReadByItsAddress:
    async def test_the_rival_a_conflict_names_reads_with_its_own_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await world.cut("z")
        await _edit(graph, entry, "z", "edited on z")
        await _edit(graph, entry, "y", "edited on y")
        await world.merge("y")
        await world.merge("z")
        await world.settle()
        rival = (await _read(graph, entry, "main")).get("revision_conflict")
        assert rival == await _revision_of(graph, entry, "edited on y"), "the input: a conflict naming y's text"

        read = await _read(graph, str(rival), "main")
        assert "error" not in read, read
        assert (read["fqn"], read["content"], read.get("revision")) == (entry, "edited on y", rival), read
        assert read.get("revision_conflict") == "", "a text read by its address is that text, not a choice"

        rendered = _format_knowledge_entry(str(rival), read)
        assert "edited on y" in rendered
        assert "<revision_text" in rendered, "the agent is told it reads one branch's text, not the entry's"
        marker = _format_knowledge_entry(entry, await _read(graph, entry, "main"))
        assert f'get_knowledge("{rival}")' in marker, "the conflict marker says how to read the rival"

    async def test_a_reading_by_the_entry_s_address_is_not_called_a_revision(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Control for the renderer: the entry read by its own address, whose text is a revision, is the entry."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await _edit(graph, entry, "y", "edited on y")

        read = await _read(graph, entry, "y")
        assert read.get("revision"), "the input: y reads its revision"
        assert "<revision_text" not in _format_knowledge_entry(entry, read)


class TestTheLineDecides:
    async def test_a_branch_s_revision_is_not_read_from_main_before_its_merge(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await _edit(graph, entry, "y", "edited on y")
        address = await _revision_of(graph, entry, "edited on y")

        on_y = await _read(graph, address, "y")
        assert on_y.get("content") == "edited on y", on_y
        on_main = await _read(graph, address, "main")
        assert on_main.get("not_found") is True, on_main
        assert "edited on y" not in str(on_main), "the branch's text does not leak through the refusal"
        assert "branch" in str(on_main.get("error")), "the refusal says why: the text is another branch's"

        await world.merge("y")
        await world.settle()
        assert (await _read(graph, address, "main")).get("content") == "edited on y", "merged, main reads it"

    async def test_a_deletion_on_a_branch_reads_as_the_entry_deleted_there(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = (await _read(graph, entry, "main"))["content"]
        await world.cut("y")
        result = await delete_knowledge(
            graph, PID, entry, writer=visibility.WriterLine(branch="y", repo_id=REPO),
        )
        assert "error" not in result, result
        rows = await graph.query(
            "MATCH (r:KnowledgeRevision {tombstone: 'true'})-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
            "RETURN r.fqn AS fqn", fqn=entry,
        )
        assert len(rows) == 1, rows

        read = await _read(graph, str(rows[0]["fqn"]), "y")
        assert "error" not in read, read
        assert read.get("deleted_at"), read
        assert read.get("content") == before, "the text the deletion was made over"
