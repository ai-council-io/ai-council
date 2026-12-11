"""A read of an entry by its address lists the texts of it the reader's line sees — and only those (ADR-233 BR-D5;
BR-4.7b).

The Knowledge page shows, beside an entry with revisions, which of its texts the selected branch sees: the one it reads,
the ancestor's text it replaced, the rival a conflict names, a deletion on the line. The list comes with the read by
address (``knowledge.reads.get_knowledge`` — what ``GET /knowledge/{fqn}`` and MCP ``get_knowledge`` are answered
from), chosen by the one rule (``visibility.ANCHOR_SEEN_BY_THE_READER``) and ranked as the choice ranks them, so its
first text is the one the read hands over. The branch graph, forks, merges and points come from a real git history
swept and settled by the sweep's own passes; edits go through the real ``update_knowledge`` and ``delete_knowledge``.
Edits are revisions.

Each case is on an input where the old code answers differently (the old: no list at all):

- a branch's edit is listed on that branch with the ancestor's text it replaced, and is NOT listed on main, which has
  not seen it — the text, its title and its address do not leak;
- on main after a merge that conflicts with main's own edit, both texts are listed, the read one first;
- a deletion on a branch is listed there as the deletion;
- a text read by its own address carries the same list;
- an entry without revisions carries no list (the control: nothing to choose among, nothing paid).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.knowledge import revisions
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.reads import get_knowledge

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

    from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import _World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str, title: str = "") -> None:
    result = await update_knowledge(
        graph, PID, entry, content=content, title=title or None, author_ids=[AUTHOR],
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result


async def _read(graph: Neo4jRepository, address: str, branch: str) -> dict[str, Any]:
    read = await get_knowledge(graph, PID, address, line=visibility.ReaderLine(branch=branch, repo_id=REPO))
    assert "error" not in read, read
    return read


def _listed(read: dict[str, Any]) -> list[tuple[str, str, bool, bool]]:
    """Each listed text as (branch, title, read here, deletion), in the list's order."""
    return [(t["branch"], t["title"], t["read_here"], t["tombstone"]) for t in read["line_texts"]]


async def _y_edits(world: _World, entry: str) -> None:
    await world.cut("y")
    await _edit(world.graph, entry, "y", "edited on y", title="the entry as y names it")
    await world.settle()


class TestABranchSEdit:
    async def test_is_listed_on_the_branch_before_the_text_it_replaced(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _y_edits(world, entry)

        on_y = await _read(graph, entry, "y")
        assert on_y["content"] == "edited on y", "the input: y reads its own edit"
        assert _listed(on_y) == [
            ("y", "the entry as y names it", True, False),
            ("main", "the entry", False, False),
        ], on_y["line_texts"]
        first, second = on_y["line_texts"]
        assert first["address"] == on_y["revision"], "the first listed is the text the read handed over"
        assert second["address"] == revisions.head_text_address(entry), "the head is named by its own address"
        assert (first["hops"], second["hops"]) == (0, 1), "y's own line, then the line it was cut from"
        assert all(t["content_hash"] for t in on_y["line_texts"])

    async def test_is_not_listed_on_a_line_it_has_not_reached(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _y_edits(world, entry)

        on_main = await _read(graph, entry, "main")
        assert _listed(on_main) == [("main", "the entry", True, False)], on_main["line_texts"]
        assert "edited on y" not in str(on_main) and "as y names it" not in str(on_main), "y's text does not leak"


class TestAConflict:
    async def test_lists_both_texts_on_the_line_that_sees_it_the_read_one_first(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await _edit(graph, entry, "y", "edited on y", title="the entry as y names it")
        await world.main_moves("c-main-edit")
        await _edit(graph, entry, "main", "edited on main", title="the entry as main names it")
        await world.merge("y")
        await world.settle()

        on_main = await _read(graph, entry, "main")
        assert on_main.get("revision_conflict") == revisions.head_text_address(entry), "the input: a conflict"
        listed = _listed(on_main)
        assert listed[0] == ("y", "the entry as y names it", True, False), listed
        addresses = [t["address"] for t in on_main["line_texts"]]
        assert on_main["revision_conflict"] in addresses, "the rival the conflict names is among the texts listed"
        assert ("main", "the entry as main names it", False, False) in listed, listed


class TestADeletion:
    async def test_on_a_branch_is_listed_there_as_the_deletion(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        result = await delete_knowledge(graph, PID, entry, writer=visibility.WriterLine(branch="y", repo_id=REPO))
        assert "error" not in result, result
        await world.settle()
        tombstone = (await graph.query(
            "MATCH (r:KnowledgeRevision {tombstone: 'true'})-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
            "RETURN r.fqn AS fqn", fqn=entry,
        ))[0]["fqn"]

        on_y = await _read(graph, str(tombstone), "y")
        assert [(t["branch"], t["read_here"], t["tombstone"]) for t in on_y["line_texts"]] == [
            ("y", True, True), ("main", False, False),
        ], on_y["line_texts"]


class TestTheSameListByEveryAddress:
    async def test_a_text_read_by_its_own_address_carries_the_entry_s_list(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _y_edits(world, entry)

        by_entry = await _read(graph, entry, "y")
        by_head = await _read(graph, revisions.head_text_address(entry), "y")
        assert by_head["content"] == "the original text", "the input: the head's own text is read"
        assert by_head["line_texts"] == by_entry["line_texts"]


class TestNothingToChooseAmong:
    async def test_an_entry_without_revisions_carries_no_list(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _, entry = await _main_with_an_entry(tmp_path, graph)
        read = await _read(graph, entry, "main")
        assert read["content"] == "the original text", read
        assert "line_texts" not in read, read
