"""An entry another entry's answer NAMES is named by the text the reader's line sees of it (ADR-233 BR-D5; BR-4.4b-2).

Two answers name a second entry beside the one asked for, by its title:

- a declared supersession, printed beside either entry on every read (``KNOWLEDGE_CONTRADICTIONS_PROJECTION``,
  through ``get_knowledge`` and ``list_knowledge``);
- the receipt of a deletion, naming the entry that covers the deleted one (``lifecycle._successor``).

The texts are written by the product's edit (``update_knowledge`` and ``delete_knowledge`` on the writer's line,
) over a real git history swept and settled
by the sweep's own passes. Each case is on an input where naming the head answers differently: the named entry
retitled on a branch, deleted on a branch, or written after the reader's fork. And the controls where the head is
the answer: ``main``'s reader, a listing with no line, a deletion of the head, and ``why_was_chosen``, whose request
carries no reader's line.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.decision_options import explain_option
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.domain.supersessions import declare_supersession

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _delete_on,
    _hash,
    _main_with_an_entry,
    _World,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_NEWER = "the newer entry"
_ON_X = "the newer entry, as x calls it"


def _line(branch: str) -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO)


async def _read(graph: Neo4jRepository, entry: str, branch: str) -> dict[str, Any]:
    read = await get_knowledge(graph, PID, entry, AUTHOR, line=_line(branch))
    assert "error" not in read, read
    return read


async def _retitle(graph: Neo4jRepository, entry: str, branch: str, title: str) -> None:
    result = await update_knowledge(
        graph, PID, entry, title=title, author_ids=[AUTHOR],
        expected_content_hash=str((await _read(graph, entry, branch))["content_hash"]),
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result and result.get("revision"), result


async def _declare(graph: Neo4jRepository, stale: str, newer: str) -> None:
    declared = await declare_supersession(graph, PID, stale, newer, "says it better", "2026-12-07T00:00:00+00:00")
    assert "error" not in declared, declared


def _named(entry: dict[str, Any]) -> list[str]:
    return [str(notice["title"]) for notice in entry.get("contradictions") or []]


async def _a_supersession(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str, str]:
    """``main`` holds an entry and the one declared to supersede it; ``x`` is cut after both."""
    world, stale = await _main_with_an_entry(tmp_path, graph)
    newer = await _write(graph, _NEWER, "says it better")
    await world.settle()
    await _declare(graph, stale, newer)
    await world.cut("x")
    return world, stale, newer


class TestTheEntryASupersessionNames:
    async def test_is_named_by_the_title_its_line_reads(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, stale, newer = await _a_supersession(tmp_path, graph)
        await _retitle(graph, newer, "x", _ON_X)
        await world.settle()

        assert _named(await _read(graph, stale, "x")) == [_ON_X]
        assert _named(await _read(graph, stale, "main")) == [_NEWER]

    async def test_is_not_named_where_its_line_deleted_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, stale, newer = await _a_supersession(tmp_path, graph)
        await _delete_on(world, newer, "x", (await _hash(graph, newer),))
        await world.settle()

        assert _named(await _read(graph, stale, "x")) == []
        assert _named(await _read(graph, stale, "main")) == [_NEWER]

    async def test_is_not_named_to_a_line_cut_before_it_was_written(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, stale = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await world.main_moves("c1")
        newer = await _write(graph, _NEWER, "says it better")
        await world.settle()
        await _declare(graph, stale, newer)

        assert _named(await _read(graph, stale, "x")) == []
        assert _named(await _read(graph, stale, "main")) == [_NEWER]

    async def test_the_listing_names_it_by_the_same_title(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, stale, newer = await _a_supersession(tmp_path, graph)
        await _retitle(graph, newer, "x", _ON_X)
        await world.settle()

        listed = await list_knowledge(graph, PID, caller_user_id=AUTHOR, line=_line("x"), apply_branch_scope=True)
        rows = {str(row["fqn"]): row for row in listed["entries"]}

        assert _named(rows[stale]) == [_ON_X]

    async def test_a_listing_with_no_line_names_it_by_its_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control, and the parameters: a listing that narrows nothing still sends the choice its scope."""
        world, stale, newer = await _a_supersession(tmp_path, graph)
        await _retitle(graph, newer, "x", _ON_X)
        await world.settle()

        listed = await list_knowledge(graph, PID, caller_user_id=AUTHOR)
        rows = {str(row["fqn"]): row for row in listed["entries"]}

        assert _named(rows[stale]) == [_NEWER]


async def _with_a_successor(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str, str]:
    world, gone = await _main_with_an_entry(tmp_path, graph)
    successor = await _write(graph, _NEWER, "says it better")
    await world.settle()
    await world.cut("x")
    return world, gone, successor


async def _delete(graph: Neo4jRepository, entry: str, branch: str, successor: str) -> dict[str, Any]:
    receipt = await delete_knowledge(
        graph, PID, entry, AUTHOR, superseded_by=successor,
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert receipt.get("deleted") is True, receipt
    return receipt


class TestADeletionsSuccessor:
    async def test_is_named_by_the_title_the_deleting_line_reads(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, gone, successor = await _with_a_successor(tmp_path, graph)
        await _retitle(graph, successor, "x", _ON_X)
        await world.settle()

        receipt = await _delete(graph, gone, "x", successor)

        assert (receipt["merged_into"], receipt["merged_into_title"]) == (successor, _ON_X), receipt

    async def test_deleted_on_that_line_is_no_successor(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The successor has to exist where the deletion is made: a pointer to a text the line deleted reads as "go
        and find it"."""
        world, gone, successor = await _with_a_successor(tmp_path, graph)
        await _delete_on(world, successor, "x", (await _hash(graph, successor),))
        await world.settle()

        receipt = await _delete(graph, gone, "x", successor)

        assert (receipt["merged_into"], receipt["superseded_by_unresolved"]) == ("", successor), receipt

    async def test_a_deletion_of_the_head_names_it_by_its_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control: a deletion on the head's own line is every line's, and names the successor's head."""
        world, gone, successor = await _with_a_successor(tmp_path, graph)
        await _retitle(graph, successor, "x", _ON_X)
        await world.settle()

        receipt = await _delete(graph, gone, "main", successor)

        assert (receipt["merged_into"], receipt["merged_into_title"]) == (successor, _NEWER), receipt


class TestWhyWasChosen:
    async def test_answers_with_the_head_s_title_its_request_carrying_no_line(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """``ExplainOptionRequest`` names no branch: the decision is named by its head, revisions or not."""
        world, decision = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _retitle(graph, decision, "x", "the decision, as x calls it")
        await world.settle()
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) MERGE (o:Option {project_id: $pid, name: 'Temporal'}) "
            "CREATE (k)-[:CHOSE {reason: 'durable', valid_from: '2026-12-07'}]->(o)",
            fqn=decision, pid=PID,
        )

        answer = await explain_option(graph, PID, "temporal", AUTHOR)

        assert [item["title"] for item in answer["chosen_by"]] == ["the entry"], answer
