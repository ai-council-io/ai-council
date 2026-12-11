"""A read of an entry by its address hands over the text the reader's line sees (ADR-233 BR-D5; BR-4.4b).

The road under test is the product's own: ``reads.get_knowledge`` with the reader's line, the read
``get_knowledge`` answers with and every write's audit row keeps as what it replaced (``prior_state``). The texts
are written by the product's edit (``update_knowledge`` on the writer's line) over a real git history swept and
settled by the sweep's own passes.

Each case is on an input where handing over the head answers differently:

- scenario 2: a branch cut before an edit on ``main`` reads the text of its fork, with that text's hash — the hash
  ``update_knowledge`` compares its ``expected_content_hash`` with on that line;
- scenario 3: an edit from a branch is read on the branch only;
- a deletion on a branch reads, on that branch, as a deleted entry with the text the deletion was made over;
- a revision's citation is read with the revision;
- what an edit from a branch replaced, as its audit row keeps it, is the branch's text.

And one where the head is the answer: a read by address is not a read by visibility — a reader whose line sees no
text of the entry still gets the entry, its head, as before revisions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.prior_state import prior_state
from graph_service.domain.knowledge.provenance_links import record_knowledge_provenance
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.domain.provenance import Citation

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _commit,
    _delete_on,
    _edit_on,
    _hash,
    _main_with_an_entry,
    _repo,
    _World,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_FILE = f"{PID}::file/src/app.py"


def _line(branch: str) -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO)


async def _read(graph: Neo4jRepository, entry: str, branch: str) -> dict[str, Any]:
    read = await get_knowledge(graph, PID, entry, AUTHOR, line=_line(branch))
    assert "error" not in read, read
    return read


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str) -> dict[str, Any]:
    result = await update_knowledge(
        graph, PID, entry, content=content, author_ids=[AUTHOR],
        expected_content_hash=str((await _read(graph, entry, branch))["content_hash"]),
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result
    return result


class TestScenarioTwo:
    async def test_a_branch_cut_before_an_edit_on_main_reads_the_text_of_its_fork(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await world.main_moves("c1")
        edit = await _edit(graph, entry, "main", "corrected on main")
        await world.settle()

        on_main, on_x = await _read(graph, entry, "main"), await _read(graph, entry, "x")
        assert (on_main["content"], on_main["content_hash"]) == ("corrected on main", edit["content_hash"])
        assert (on_x["content"], on_x["content_hash"]) == (_ORIGINAL, before)

    async def test_the_hash_read_on_the_branch_is_the_one_its_edit_is_compared_with(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The read's hash is what the writer sends back: on the branch it must be the branch's, or every edit there
        is refused as written over a version it never read."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await world.main_moves("c1")
        await _edit(graph, entry, "main", "corrected on main")
        await world.settle()

        edit = await _edit(graph, entry, "x", "the branch's own wording")

        assert (await _read(graph, entry, "x"))["content"] == "the branch's own wording", edit


class TestScenarioThree:
    async def test_an_edit_from_a_branch_is_read_on_the_branch_only(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        edit = await _edit(graph, entry, "x", "edited on x")
        await world.settle()

        on_x, on_main = await _read(graph, entry, "x"), await _read(graph, entry, "main")
        assert (on_x["content"], on_x["content_hash"]) == ("edited on x", edit["content_hash"])
        assert (on_main["content"], on_main["content_hash"]) == (_ORIGINAL, before)

    async def test_a_revision_s_citation_is_read_with_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """BR-4.3c-2b-3: a citation belongs to the text it cites — the head cites nothing here."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        revision = str((await _edit(graph, entry, "x", "edited on x"))["revision"])
        cited = await record_knowledge_provenance(graph, PID, revision, citation=Citation(paths=["src/app.py"]))
        assert "error" not in cited, cited
        await world.settle()

        assert (await _read(graph, entry, "x"))["cited_files"] == ["src/app.py"]
        assert (await _read(graph, entry, "main"))["cited_files"] == []


class TestADeletionOnABranch:
    async def test_reads_there_as_deleted_with_the_text_it_was_made_over(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await _delete_on(world, entry, "x", (before,))
        await world.settle()

        on_x, on_main = await _read(graph, entry, "x"), await _read(graph, entry, "main")
        assert on_x.get("deleted_at"), on_x
        assert (on_x["content"], on_x["content_hash"]) == (_ORIGINAL, before)
        assert "deleted_at" not in on_main, on_main
        assert on_main["content"] == _ORIGINAL


class TestAReaderWhoseLineSeesNoTextOfTheEntry:
    async def test_still_gets_the_entry_by_its_address_the_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """A read by address answers whatever the line sees — what it gets is the only thing the line decides."""
        world = _World(graph, _repo(tmp_path))
        _commit(world.work, "c0")
        await world.sweep()
        await world.cut("y")
        await world.cut("x")
        entry = await _write(graph, "the entry of y", _ORIGINAL, branch="y")
        await world.settle()
        await _edit_on(world, entry, "x", "a text of x", (await _hash(graph, entry),))
        await world.settle()

        on_main = await _read(graph, entry, "main")
        assert on_main["content"] == _ORIGINAL, on_main


class TestWhatAnEditFromABranchReplaced:
    async def test_is_the_branch_s_text(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The audit row of a write keeps what that write replaced: on a branch, the branch's text."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit(graph, entry, "x", "edited on x")
        await world.settle()

        before = await prior_state(graph, PID, entry, AUTHOR, line=_line("x"))

        assert before is not None and before["content"] == "edited on x", before
