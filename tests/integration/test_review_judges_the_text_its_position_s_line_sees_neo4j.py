"""Knowledge review judges the text its position's LINE sees of an entry (ADR-233 BR-D5; BR-4.4d-1).

A review position is one entry's position on one line (`:KnowledgeClaim`). With revisions, an entry has a text per
line, so the code task given on a line, and the verdict applied there, are about the text a reader standing on that
line gets — never the head, whatever line the head stands on:

- the task handed to the reviewer names that text's title, hash and length (`claim_line_text.task_entries`);
- the applier judges a verdict against that text's hash (`claim_application.entries_on_line`);
- a position is written only over that text: the compare-and-set of `claims.apply_claim_delta` reads it, and an entry
  its line deleted takes no position there.

The texts are written by the product's edit (`update_knowledge` and `delete_knowledge` on the writer's line,
) over a real git history swept and settled by
the sweep's own passes. Each case is on an input where the head answers differently: the entry edited on a branch, or
deleted there. The controls are `main`'s, where the head is the text.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.claim_application import entries_on_line as applier_entries
from graph_service.domain.claim_line_text import ReviewLine, task_entries
from graph_service.domain.claims import (
    REFUSED_ENTRY_CHANGED,
    REFUSED_ENTRY_NOT_REVIEWABLE,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    DeltaOutcome,
    Provenance,
    apply_claim_delta,
)
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.reads import get_knowledge

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _hash,
    _main_with_an_entry,
    _World,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_ON_X = "what x says about it now, at some length"
_TITLE_ON_X = "the entry, as x calls it"


async def _seen_hash(graph: Neo4jRepository, entry: str, branch: str) -> str:
    read = await get_knowledge(graph, PID, entry, AUTHOR, line=visibility.ReaderLine(branch=branch, repo_id=REPO))
    assert "error" not in read, read
    return str(read["content_hash"])


async def _edited_on_x(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str]:
    """``main`` holds an entry; ``x``, cut after it, edits it — a revision of ``x``'s line."""
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await world.cut("x")
    edited = await update_knowledge(
        graph, PID, entry, title=_TITLE_ON_X, content=_ON_X, author_ids=[AUTHOR],
        expected_content_hash=await _seen_hash(graph, entry, "x"),
        writer=visibility.WriterLine(branch="x", repo_id=REPO),
    )
    assert isinstance(edited, dict) and edited.get("revision"), edited
    await world.settle()
    return world, entry


async def _deleted_on_x(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str]:
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await world.cut("x")
    receipt = await delete_knowledge(graph, PID, entry, AUTHOR, writer=visibility.WriterLine(branch="x", repo_id=REPO))
    assert receipt.get("deleted") is True, receipt
    await world.settle()
    return world, entry


def _add(entry: str, hash_read: str) -> ClaimOp:
    return ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read=hash_read,
        content=ClaimContent(kind="code_description", check=CodeCheck(commit="c0")),
        provenance=Provenance(review_run="run-1", model="model-x"),
    )


async def _apply(graph: Neo4jRepository, branch: str, op: ClaimOp) -> DeltaOutcome:
    return await apply_claim_delta(graph, line=ReviewLine(PID, REPO, branch), ops=[op])


class TestAVerdictIsWrittenOverTheTextItsLineSees:
    async def test_the_line_s_own_text_takes_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry = await _edited_on_x(tmp_path, graph)

        outcome = await _apply(graph, "x", _add(entry, await _seen_hash(graph, entry, "x")))

        assert [a.entry_fqn for a in outcome.applied] == [entry], outcome

    async def test_the_head_s_text_is_another_text_there(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """A reviewer handed the head on ``x`` read what ``x``'s readers do not get: the verdict is stale."""
        _world, entry = await _edited_on_x(tmp_path, graph)

        outcome = await _apply(graph, "x", _add(entry, await _hash(graph, entry)))

        assert [(r.entry_fqn, r.reason) for r in outcome.refused] == [(entry, REFUSED_ENTRY_CHANGED)], outcome

    async def test_on_main_the_head_is_the_text(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control: the edit on ``x`` stays there."""
        _world, entry = await _edited_on_x(tmp_path, graph)

        outcome = await _apply(graph, "main", _add(entry, await _hash(graph, entry)))

        assert [a.entry_fqn for a in outcome.applied] == [entry], outcome

    async def test_an_entry_its_line_deleted_takes_no_position_there(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _world, entry = await _deleted_on_x(tmp_path, graph)
        head = await _hash(graph, entry)

        on_x = await _apply(graph, "x", _add(entry, head))
        on_main = await _apply(graph, "main", _add(entry, head))

        assert [(r.entry_fqn, r.reason) for r in on_x.refused] == [(entry, REFUSED_ENTRY_NOT_REVIEWABLE)], on_x
        assert [a.entry_fqn for a in on_main.applied] == [entry], on_main


class TestTheApplierReadsTheTextOfTheVerdictsLine:
    async def test_its_hash_on_the_line_that_edited_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry = await _edited_on_x(tmp_path, graph)

        on_x = await applier_entries(graph, ReviewLine(PID, REPO, "x"), [entry])
        on_main = await applier_entries(graph, ReviewLine(PID, REPO, "main"), [entry])

        assert on_x[entry][0].content_hash == await _seen_hash(graph, entry, "x")
        assert on_main[entry][0].content_hash == await _hash(graph, entry)
        assert on_x[entry][0].content_hash != on_main[entry][0].content_hash

    async def test_an_entry_its_line_deleted_is_not_reviewable_there(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _world, entry = await _deleted_on_x(tmp_path, graph)

        on_x = await applier_entries(graph, ReviewLine(PID, REPO, "x"), [entry])
        on_main = await applier_entries(graph, ReviewLine(PID, REPO, "main"), [entry])

        assert (on_x[entry][0].reviewable, on_main[entry][0].reviewable) == (False, True)


class TestTheTaskNamesTheTextOfItsLine:
    async def test_title_hash_and_length_of_the_line_s_text(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, entry = await _edited_on_x(tmp_path, graph)

        on_x = await task_entries(graph, ReviewLine(PID, REPO, "x"), [entry])
        on_main = await task_entries(graph, ReviewLine(PID, REPO, "main"), [entry])

        assert (on_x[entry]["title"], on_x[entry]["content_hash"], on_x[entry]["chars"]) == (
            _TITLE_ON_X, await _seen_hash(graph, entry, "x"), len(_ON_X),
        )
        assert (on_main[entry]["title"], on_main[entry]["content_hash"]) == ("the entry", await _hash(graph, entry))
