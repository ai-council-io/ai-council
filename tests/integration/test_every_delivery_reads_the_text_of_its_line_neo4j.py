"""Every delivery of an entry to a reader of code hands over the text the reader's line sees (ADR-233 BR-D5; BR-4.4a).

The roads under test are the product's own: the hook's reads by entity and by path
(``get_knowledge_for_entity``, ``get_knowledge_for_entities``), the brief's (``get_knowledge_for_briefing``) and the
read of a replacement by its address (``knowledge_by_address``), each with the reader's line and the branch scope on.
The texts are written by the product's edit (``update_knowledge`` on the writer's line, with
), over a real git history swept and settled
by the sweep's own passes.

Each case is on an input where handing over the head answers differently:

- scenario 2: a branch cut before an edit on ``main`` is delivered the text of its fork, with that text's hash;
- scenario 3: an edit from a branch is delivered on the branch only;
- a deletion on a branch takes the entry out of that branch's delivery only;
- a file cited by a branch's text only reaches readers who get that text (BR-D4: a TOUCHED edge belongs to the
  texts it names);
- a machine draft reviewed from a branch is that branch's revision without the draft's stamp: delivered there, still a
  draft everywhere else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.provenance_links import LINK_TOUCHED_CYPHER
from graph_service.domain.knowledge.reads import (
    get_knowledge_for_briefing,
    get_knowledge_for_entities,
    get_knowledge_for_entity,
    knowledge_by_address,
)

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _delete_on,
    _hash,
    _main_with_an_entry,
    _World,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

    Road = Callable[[Neo4jRepository, str, str], Awaitable[list[dict[str, Any]]]]

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_FILE = f"{PID}::file/src/app.py"


def _line(branch: str) -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO)


async def _by_entity(graph: Neo4jRepository, branch: str, _entry: str) -> list[dict[str, Any]]:
    return await get_knowledge_for_entity(graph, PID, _FILE, line=_line(branch), apply_branch_scope=True)


async def _by_path(graph: Neo4jRepository, branch: str, _entry: str) -> list[dict[str, Any]]:
    return await get_knowledge_for_entities(graph, PID, [_FILE], line=_line(branch), apply_branch_scope=True)


async def _brief(graph: Neo4jRepository, branch: str, _entry: str) -> list[dict[str, Any]]:
    return await get_knowledge_for_briefing(graph, PID, _FILE, line=_line(branch), apply_branch_scope=True)


async def _by_address(graph: Neo4jRepository, branch: str, entry: str) -> list[dict[str, Any]]:
    return await knowledge_by_address(graph, PID, [_FILE], [entry], line=_line(branch), apply_branch_scope=True)


ROADS = [
    pytest.param(_by_entity, id="hook-by-entity"),
    pytest.param(_by_path, id="hook-by-path"),
    pytest.param(_brief, id="brief"),
    pytest.param(_by_address, id="replacement-by-address"),
]


async def _a_file(graph: Neo4jRepository) -> None:
    async with graph.write_transaction("File") as tx:
        await tx.query("CREATE (f:Entity:File {fqn: $fqn, project_id: $pid, path: 'src/app.py'})", fqn=_FILE, pid=PID)


async def _documents_the_file(graph: Neo4jRepository, entry: str) -> None:
    await graph.query(
        "MATCH (f:File {fqn: $file}) MATCH (k:KnowledgeEntry {fqn: $entry}) "
        "MERGE (k)-[:DOCUMENTS {patterns: '[\"src/app.py\"]'}]->(f)",
        file=_FILE, entry=entry,
    )


async def _documented(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str]:
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await _a_file(graph)
    await _documents_the_file(graph, entry)
    return world, entry


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str) -> dict[str, Any]:
    result = await update_knowledge(
        graph, PID, entry, content=content, author_ids=[AUTHOR], expected_content_hash=await _hash(graph, entry),
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result
    return result


async def _delivered(road: Road, graph: Neo4jRepository, branch: str, entry: str) -> dict[str, Any] | None:
    """The delivered row of ``entry`` on ``branch``'s line, or None when it is not delivered."""
    rows = [row for row in await road(graph, branch, entry) if row.get("fqn") == entry]
    assert len(rows) <= 1, rows
    return rows[0] if rows else None


async def _text(road: Road, graph: Neo4jRepository, branch: str, entry: str) -> tuple[str, str] | None:
    row = await _delivered(road, graph, branch, entry)
    return None if row is None else (str(row["content"]), str(row["content_hash"]))


@pytest.mark.parametrize("road", ROADS)
class TestEveryRoadDeliversTheTextOfTheReadersLine:
    async def test_a_branch_cut_before_an_edit_on_main_gets_the_text_of_its_fork(
        self, graph: Neo4jRepository, tmp_path: Path, road: Road,
    ) -> None:
        """Scenario 2: the branch is delivered Monday's text and Monday's hash; main is delivered the edit."""
        world, entry = await _documented(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await world.main_moves("c1")
        edit = await _edit(graph, entry, "main", "corrected on main")
        await world.settle()

        assert await _text(road, graph, "main", entry) == ("corrected on main", edit["content_hash"])
        assert await _text(road, graph, "x", entry) == (_ORIGINAL, before)

    async def test_an_edit_from_a_branch_is_delivered_on_the_branch_only(
        self, graph: Neo4jRepository, tmp_path: Path, road: Road,
    ) -> None:
        """Scenario 3: until it is merged, main is delivered the head."""
        world, entry = await _documented(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        edit = await _edit(graph, entry, "x", "edited on x")
        await world.settle()

        assert await _text(road, graph, "x", entry) == ("edited on x", edit["content_hash"])
        assert await _text(road, graph, "main", entry) == (_ORIGINAL, before)

    async def test_a_deletion_on_a_branch_takes_the_entry_out_of_that_branch_s_delivery_only(
        self, graph: Neo4jRepository, tmp_path: Path, road: Road,
    ) -> None:
        world, entry = await _documented(tmp_path, graph)
        await world.cut("x")
        await _delete_on(world, entry, "x", (await _hash(graph, entry),))
        await world.settle()

        assert await _delivered(road, graph, "x", entry) is None
        assert await _text(road, graph, "main", entry) is not None


class TestAFileCitedByABranchsText:
    async def test_reaches_the_readers_who_get_that_text_only(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """BR-D4: the entry's TOUCHED edge names the texts citing the file; main gets the head, which cites nothing."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _a_file(graph)
        await world.cut("x")
        revision = str((await _edit(graph, entry, "x", "edited on x, citing the file"))["revision"])
        await graph.query(LINK_TOUCHED_CYPHER, fqn=revision, pid=PID, files=[_FILE], source="session")
        await world.settle()

        on_x = await _delivered(_by_path, graph, "x", entry)
        assert on_x is not None and on_x["content"] == "edited on x, citing the file", on_x
        assert on_x["touched_only"] is True
        assert await _delivered(_by_path, graph, "main", entry) is None, "the head cites no file"

    async def test_cited_by_the_head_reaches_main(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control: the same edge written for the head's text is delivered where the head is read."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _a_file(graph)
        await graph.query(LINK_TOUCHED_CYPHER, fqn=entry, pid=PID, files=[_FILE], source="session")
        await world.settle()

        on_main = await _delivered(_by_path, graph, "main", entry)
        assert on_main is not None and on_main["content"] == _ORIGINAL, on_main


class TestAMachineDraftReviewedFromABranch:
    @pytest.mark.parametrize("road", ROADS)
    async def test_is_delivered_on_the_branch_and_stays_a_draft_elsewhere(
        self, graph: Neo4jRepository, tmp_path: Path, road: Road,
    ) -> None:
        """BR-4.3c-2b-2: the review is the branch's revision without the stamp; the head keeps the draft's."""
        world, _ = await _main_with_an_entry(tmp_path, graph)
        await _a_file(graph)
        written = await create_knowledge(
            graph, PID, "changelog", "a captured change", "what the machine wrote", author_ids=[AUTHOR],
            layer=EntryLayer(provisional=True), provenance_source="mr", work_ref="mr:7",
            anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
        )
        draft = str(written["fqn"])
        await _documents_the_file(graph, draft)
        await world.settle()
        await world.cut("x")
        review = await _edit(graph, draft, "x", "what the author stands behind")
        await world.settle()

        assert await _text(road, graph, "x", draft) == ("what the author stands behind", review["content_hash"])
        assert await _delivered(road, graph, "main", draft) is None, "main's draft was delivered as knowledge"
