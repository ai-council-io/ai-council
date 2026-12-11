"""The head's text is read by its own address, ``<entry>@head``, and a conflict whose rival is the head names it so
(ADR-233 BR-D5; BR-4.6b-2b-1).

A conflict's rival may be the head — main's own edit, made after a branch was cut, read on main beside the branch's
merged text. The entry's own address cannot name that text: read from main it gives the text main reads, the winner.
So an agent told "read the other text with get_knowledge(<entry>)" read the winner a second time, and a review
staged both sides of the pair task by address got the winner twice. The roads under test are the product's own:
``knowledge.reads.get_knowledge`` (what ``get_knowledge`` over MCP and the review's staging of bodies are answered
from), the renderer an agent reads, the edit through ``knowledge.entries.update_knowledge``, the review's pass and the
lease a run takes. The branch graph, forks, merges and points come from a real git history swept and settled by the
sweep's own passes. Edits are revisions.

Each case is on an input where the old code answers differently:

- the conflict names the head rival ``<entry>@head`` (the old: the entry's address), and that address reads the head's
  own text, said to be the head's — not the winner, which the entry's address reads (the old: no such address);
- the review's pair task names the rival by that address, and the two texts its run stages by address differ — the
  winner and the head (the old: the winner twice);
- an edit from the line that sees the conflict is made from both texts and ends it (the writer finds the rival's hash
  by the new address);
- the head of an entry written on a branch is not read by its address from a line the branch has not reached, and
  the refusal says why without the text (the control: its own branch reads it).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.claim_review_queue import lease_claim_reviews
from graph_service.domain.knowledge import revisions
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
    _write,
)
from tests.integration.test_two_branches_edits_of_one_entry_go_to_review_neo4j import _conflict_tasks, _pass

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

    from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import _World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str, title: str = "") -> dict[str, Any]:
    result = await update_knowledge(
        graph, PID, entry, content=content, title=title or None, author_ids=[AUTHOR],
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result
    return result


async def _read(graph: Neo4jRepository, address: str, branch: str) -> dict[str, Any]:
    return await get_knowledge(graph, PID, address, line=visibility.ReaderLine(branch=branch, repo_id=REPO))


async def _revision_hash(graph: Neo4jRepository, entry: str, content: str, *, based_on: bool = False) -> Any:  # noqa: ANN401
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) WHERE r.content = $content "
        "RETURN r.content_hash AS hash, r.based_on AS on",
        fqn=entry, content=content,
    )
    assert len(rows) == 1, rows
    return json.loads(rows[0]["on"]) if based_on else str(rows[0]["hash"])


async def _the_head_is_the_rival(world: _World, entry: str) -> None:
    """y is cut and edits the entry; main edits its own text after; y is merged: main reads y's text, the head is the
    rival."""
    await world.cut("y")
    await _edit(world.graph, entry, "y", "edited on y", title="the entry as y names it")
    await world.main_moves("c-main-edit")
    await _edit(world.graph, entry, "main", "edited on main", title="the entry as main names it")
    await world.merge("y")
    await world.settle()


class TestTheHeadRivalHasItsOwnAddress:
    async def test_the_conflict_names_it_and_the_address_reads_the_head_s_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _the_head_is_the_rival(world, entry)
        winner = await _read(graph, entry, "main")
        assert winner["content"] == "edited on y", "the input: main reads y's merged text"

        address = revisions.head_text_address(entry)
        assert winner.get("revision_conflict") == address, winner

        head = await _read(graph, address, "main")
        assert "error" not in head, head
        assert (head["fqn"], head["content"], head["title"]) == (entry, "edited on main", "the entry as main names it")
        assert head.get("revision") == address, "the text handed over is named by its address"
        assert head.get("revision_conflict") == "", "a text read by its address is that text, not a choice"

        rendered = _format_knowledge_entry(address, head)
        assert "<revision_text" in rendered and "head" in rendered, rendered
        marker = _format_knowledge_entry(entry, winner)
        assert f'get_knowledge("{address}")' in marker, "the marker names an address that reads the other text"

    async def test_an_edit_from_a_line_that_sees_it_is_made_from_both_and_ends_it_when_merged(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """w, cut after the merge, sees the conflict and edits: the edit names both texts — the head's found by its
        own address — and once merged, main reads it without a conflict. (An edit on main itself, the head's own
        line, ends it whatever it names: the old head becomes main's history.)"""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _the_head_is_the_rival(world, entry)
        await world.cut("w")
        assert (await _read(graph, entry, "w")).get("revision_conflict"), "the input: w sees the conflict"
        head_hash = await _hash(graph, entry)
        on_y = await _revision_hash(graph, entry, "edited on y")

        await _edit(graph, entry, "w", "both texts reconciled")

        written = await _revision_hash(graph, entry, "both texts reconciled", based_on=True)
        assert sorted(written) == sorted([on_y, head_hash]), "made from both: the head's text is named too"
        await world.merge("w")
        await world.settle()
        after = await _read(graph, entry, "main")
        assert (after["content"], after.get("revision_conflict")) == ("both texts reconciled", ""), after


class TestTheReviewStagesTwoTexts:
    async def test_the_pair_task_names_the_head_and_its_two_sides_read_differently(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _the_head_is_the_rival(world, entry)
        await _pass(graph)
        tasks = await _conflict_tasks(graph)
        assert [t["other"] for t in tasks] == [revisions.head_text_address(entry)], tasks

        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="run-1", limit=5, lease_for=timedelta(minutes=10),
            now=datetime.now(UTC) + timedelta(hours=2),
        )
        assert await _conflict_tasks(graph, status="obsolete") == [], "not closed as «the other entry is gone»"
        item = next(i for i in lease.items if i.request_fqn == tasks[0]["fqn"])
        assert item.other_entry_title == "the entry as main names it", item

        # What the run stages: each side of the pair by its address, on the lease's line
        # (`stage_knowledge_review_bodies` -> GetKnowledge(fqn, branch)).
        staged = [(await _read(graph, fqn, "main"))["content"] for fqn in (item.entry_fqn, item.other_entry_fqn)]
        assert staged == ["edited on y", "edited on main"], staged


class TestTheLineDecides:
    async def test_a_head_written_on_a_branch_is_not_read_from_a_line_it_has_not_reached(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        entry = await _write(graph, "y's own entry", "written on y", branch="y")
        await world.settle()
        address = revisions.head_text_address(entry)

        on_y = await _read(graph, address, "y")
        assert on_y.get("content") == "written on y", on_y
        on_main = await _read(graph, address, "main")
        assert on_main.get("not_found") is True, on_main
        assert "written on y" not in str(on_main), "the branch's text does not leak through the refusal"
        assert "branch" in str(on_main.get("error")), "the refusal says why: the text is another branch's"

    async def test_an_address_of_no_entry_is_not_found(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        await _main_with_an_entry(tmp_path, graph)
        read = await _read(graph, revisions.head_text_address(f"{PID}::knowledge/note/none"), "main")
        assert read.get("not_found") is True and read.get("error") == "Knowledge entry not found", read
