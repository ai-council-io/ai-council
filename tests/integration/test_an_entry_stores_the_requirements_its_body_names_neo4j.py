"""An entry stores beside its body the requirement numbers the body names, and the rule that read them (KR-51).

Every writer of a body in graph-service, driven for real on a real store and read back: creation, an edit of the
body — the numbers follow it, gone when the line is — an edit that leaves the body, the revalidation that repairs a
diagram, a merge, an import, and the start's repair of a body carrying its call's markup. Then the start's pass that
gives the numbers to the entries written before they were stored, or read by another rule: it reads every one, a
second pass none, it never writes over the numbers a writer stored while it read the body, and no statement of it
reads more characters of bodies than it declares.

The known answer is the writer's own function over the body as stored (`entry_requirements.requirement_props`): a
fixture typed to match the reader would vouch for the reader's belief.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.requirements import REQUIREMENTS_NAMED_RULE
from graph_service.diagram_validation import ValidationOutcome
from graph_service.domain.call_markup_repair import repair_knowledge_call_markup
from graph_service.domain.entry_requirements import (
    READ_BODIES_CYPHER,
    complete_requirements_named,
    requirement_props,
)
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.domain.knowledge.merge import merge_knowledge
from graph_service.domain.knowledge.revalidation import revalidate_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "e3e3e3e3-1111-2222-3333-444444444444"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-45")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _stored(graph: Neo4jRepository, fqn: str) -> dict[str, Any]:
    [row] = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.content AS content, k.content_hash AS content_hash, "
        "k.requirements_named AS named, k.requirements_named_rule AS rule",
        fqn=fqn,
    )
    return row


async def _holds_what_its_body_names(graph: Neo4jRepository, fqn: str, numbers: str) -> None:
    """The numbers stored are the writer's function over the body stored — and the ones the test expects."""
    row = await _stored(graph, fqn)
    assert {"requirements_named": row["named"], "requirements_named_rule": row["rule"]} == requirement_props(
        str(row["content"] or ""),
    ), row
    assert row["named"] == numbers and row["rule"] == REQUIREMENTS_NAMED_RULE, row


async def _without_its_numbers(graph: Neo4jRepository, fqn: str) -> None:
    """An entry as a writer before KR-51 left it — the body and its hash, no numbers and no rule."""
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) REMOVE k.requirements_named, k.requirements_named_rule", fqn=fqn,
    )


async def _note(graph: Neo4jRepository, title: str, body: str) -> str:
    return str((await create_knowledge(graph, PID, "note", title, body, tags=["x"], affected_patterns=[]))["fqn"])


class _AddsALine:
    """A validator that repairs a diagram by adding a line naming a requirement — a body the revalidation writes."""

    async def validate(self, content: str, fmt: str) -> ValidationOutcome:
        return ValidationOutcome(
            content=content + "\n- Требования: R-KR-07.\n", fmt=fmt, state="valid",
            fixes=[{"rule": "test", "message": "a line added"}],
        )


class TestEveryWriterOfABodyStoresTheNumbersItNames:
    async def test_creation(self, graph: Neo4jRepository) -> None:
        fqn = await _note(graph, "KC-1 · an item", "- Требования: R-KR-02, R-KR-01.\n")

        await _holds_what_its_body_names(graph, fqn, '["R-KR-01", "R-KR-02"]')

    async def test_an_edit_of_the_body_and_one_that_takes_the_line_away(self, graph: Neo4jRepository) -> None:
        fqn = await _note(graph, "KC-1 · an item", "- Требования: R-KR-01.\n")

        await update_knowledge(graph, PID, fqn, content="- Требования: R-KR-03…05.\n")
        await _holds_what_its_body_names(graph, fqn, '["R-KR-03", "R-KR-04", "R-KR-05"]')
        await update_knowledge(graph, PID, fqn, content="Nothing is closed here any more.\n")
        await _holds_what_its_body_names(graph, fqn, "[]")

    async def test_an_edit_that_leaves_the_body_leaves_the_numbers(self, graph: Neo4jRepository) -> None:
        fqn = await _note(graph, "KC-1 · an item", "- Требования: R-KR-01.\n")

        await update_knowledge(graph, PID, fqn, tags=["y"], title="KC-1 · renamed")

        await _holds_what_its_body_names(graph, fqn, '["R-KR-01"]')

    async def test_the_revalidation_that_repairs_a_diagram(self, graph: Neo4jRepository) -> None:
        fqn = await _note(graph, "a diagram", "```mermaid\nflowchart TD\n  A --> B\n```\n")
        await _without_its_numbers(graph, fqn)

        outcome = await revalidate_knowledge(graph, PID, validator=_AddsALine())

        assert [r["fqn"] for r in outcome["repaired"]] == [fqn], outcome
        await _holds_what_its_body_names(graph, fqn, '["R-KR-07"]')

    async def test_a_merge(self, graph: Neo4jRepository) -> None:
        target = await _note(graph, "KC-1 · an item", "- Требования: R-KR-01.\n")
        source = await _note(graph, "KC-2 · an item", "- Требования: R-KR-02.\n")

        merged = await merge_knowledge(
            graph, PID, target, [source], "- Требования: R-KR-01.\n\n*Merged from KC-2*\n\n- Требования: R-KR-02.\n",
        )

        assert "error" not in merged, merged
        await _holds_what_its_body_names(graph, target, '["R-KR-01", "R-KR-02"]')

    async def test_an_import(self, graph: Neo4jRepository) -> None:
        imported = await import_knowledge(
            graph, project_id=PID, target_fqn=f"{PID}::knowledge/note/imported", source_fqn="src::knowledge/note/x",
            entry_type="note", title="KC-9 · arrived in a bundle", content="- Requirements: R-KR-09.\n",
            fmt="markdown", tags=["x"], affected_patterns=[], author_ids=[],
        )

        await _holds_what_its_body_names(graph, str(imported["final_fqn"]), '["R-KR-09"]')

    async def test_the_start_s_repair_of_a_body_carrying_its_call_s_markup(self, graph: Neo4jRepository) -> None:
        fqn = await _note(graph, "KC-3 · glued", "- Требования: R-KR-03.\n</content>\n")
        await _without_its_numbers(graph, fqn)

        outcome = await repair_knowledge_call_markup(graph)

        assert [r.fqn for r in outcome.repaired] == [fqn], outcome
        await _holds_what_its_body_names(graph, fqn, '["R-KR-03"]')


class _SpyingRepository:
    """The real store, with the bodies each read asked for — and, once, a writer's edit of one of them between the
    read of its batch and the pass's write of that batch."""

    def __init__(self, repo: Neo4jRepository, edit_after_read: Any = None) -> None:  # noqa: ANN401 — a coroutine fn
        self.repo = repo
        self.edit_after_read = edit_after_read
        self.asked: list[list[str]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
        rows = await self.repo.query(cypher, **params)
        if cypher == READ_BODIES_CYPHER:
            self.asked.append(list(params["fqns"]))
            if self.edit_after_read is not None:
                edit, self.edit_after_read = self.edit_after_read, None
                await edit()
        return rows


class TestTheStartGivesTheNumbersToTheEntriesWrittenBefore:
    async def test_every_entry_without_them_is_read_and_a_second_pass_reads_none(self, graph: Neo4jRepository) -> None:
        named = await _note(graph, "KC-1 · an item", "- Требования: R-KR-01.\n")
        none = await _note(graph, "a note", "Nothing is closed here.\n")
        stale = await _note(graph, "KC-2 · an item", "- Требования: R-KR-02.\n")
        kept = await _note(graph, "KC-4 · an item", "- Требования: R-KR-04.\n")
        for fqn in (named, none):
            await _without_its_numbers(graph, fqn)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.requirements_named = '[\"R-KR-09\"]', "
            "k.requirements_named_rule = 'a-rule-of-before'", fqn=stale,
        )

        first = await complete_requirements_named(graph)
        second = await complete_requirements_named(graph)

        assert (first.read, first.written, first.changed) == (3, 3, 0), first
        assert (second.read, second.written, second.changed) == (0, 0, 0), second
        await _holds_what_its_body_names(graph, named, '["R-KR-01"]')
        await _holds_what_its_body_names(graph, none, "[]")
        await _holds_what_its_body_names(graph, stale, '["R-KR-02"]')
        await _holds_what_its_body_names(graph, kept, '["R-KR-04"]')

    async def test_a_body_its_writer_changed_while_the_pass_read_it_keeps_the_writer_s_numbers(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await _note(graph, "KC-1 · an item", "- Требования: R-KR-01.\n")
        await _without_its_numbers(graph, fqn)

        async def edit() -> None:
            await update_knowledge(graph, PID, fqn, content="- Требования: R-KR-06.\n")

        spy = _SpyingRepository(graph, edit)
        outcome = await complete_requirements_named(spy)  # type: ignore[arg-type]

        assert spy.asked == [[fqn]] and (outcome.read, outcome.written, outcome.changed) == (1, 0, 1), outcome
        await _holds_what_its_body_names(graph, fqn, '["R-KR-06"]')

    async def test_no_statement_reads_more_characters_of_bodies_than_it_declares(self, graph: Neo4jRepository) -> None:
        sizes = [3_000] * 7 + [25_000, 9_000, 1_000]
        written = [await _note(graph, f"KC-{i} · an item", "x" * size + f"\n- Требования: R-KR-{i + 1}.\n")
                   for i, size in enumerate(sizes)]
        for fqn in written:
            await _without_its_numbers(graph, fqn)
        length = {
            str(row["fqn"]): int(row["chars"])
            for row in await graph.query("MATCH (k:KnowledgeEntry) RETURN k.fqn AS fqn, k.content_chars AS chars")
        }
        spy = _SpyingRepository(graph)

        outcome = await complete_requirements_named(spy, limit=10_000)  # type: ignore[arg-type]

        assert outcome.read == len(written) and sorted(f for asked in spy.asked for f in asked) == sorted(written)
        assert all(sum(length[f] for f in asked) <= 10_000 or len(asked) == 1 for asked in spy.asked), [
            [length[f] for f in asked] for asked in spy.asked
        ]
        assert len(spy.asked) > 1, "the declared bound split nothing — the world cannot tell a bound from none"
        for i, fqn in enumerate(written):
            await _holds_what_its_body_names(graph, fqn, f'["R-KR-{i + 1}"]')
