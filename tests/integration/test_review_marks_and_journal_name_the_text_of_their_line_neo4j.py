"""What knowledge review tells a reader beside an entry, and its journal, name the text of the line read (BR-4.4d-4).

Four answers name an entry, or measure it, beside what review found:

- the mark beside a delivered entry (`claim_delivery.delivered_claims`, every surface: the hook, the brief,
  ``get_knowledge``, the listing, `entry_claims`): ``of_earlier_text`` — the mark was set on another text than the
  one the reader reads — and the titles of the entries review relates it to;
- `claim_delivery.entry_marks` (KC-4.1): the marked entry's title, and the title of the entry an author declared
  replaces it;
- the journal (`claim_journal.list_claim_deltas`) and the verdicts not applied (`claim_journal.list_proposals`): the
  title of each row's entry, and of a pair's other entry, as the row's line reads them.

The texts are written by the product's edit (``update_knowledge`` and ``delete_knowledge`` on the writer's line,
) over a real git history swept and settled
by the sweep's own passes. Each case is on an input where the head answers differently — the entry edited, retitled
or deleted on branch ``x`` — and has its control where the head is the text: ``main``'s reader and rows, and a reader
whose reads are not narrowed by its line.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.branches import branch_fqn
from graph_service.domain.claim_delivery import ClaimsAsked, delivered_claims, entry_claims, entry_marks
from graph_service.domain.claim_journal import list_claim_deltas, list_proposals
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import REQUEST_ANSWERED
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, Provenance, apply_claim_delta
from graph_service.domain.knowledge.entries import update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.domain.supersessions import declare_supersession

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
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

_HEAD_TITLE = "the entry"
_X_TITLE = "the entry, as x calls it"
_NEWER = "the newer entry"
_NEWER_ON_X = "the newer entry, as x calls it"


def _line(branch: str) -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO)


async def _seen_hash(graph: Neo4jRepository, entry: str, branch: str) -> str:
    read = await get_knowledge(graph, PID, entry, AUTHOR, line=_line(branch))
    assert "error" not in read, read
    return str(read["content_hash"])


async def _edit(graph: Neo4jRepository, entry: str, branch: str, title: str, content: str = "") -> None:
    edited = await update_knowledge(
        graph, PID, entry, title=title, content=content or None, author_ids=[AUTHOR],
        expected_content_hash=await _seen_hash(graph, entry, branch),
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(edited, dict) and "error" not in edited and edited.get("revision"), edited


async def _position(graph: Neo4jRepository, entry: str, branch: str) -> None:
    """A verdict applied on ``branch`` over the text that line reads — a position there and a row of the journal."""
    outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, branch), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read=await _seen_hash(graph, entry, branch),
        content=ClaimContent(kind="code_description", check=CodeCheck(commit="c0")),
        provenance=Provenance(review_run="run-1", model="model-x"),
    )])
    assert [a.entry_fqn for a in outcome.applied] == [entry], outcome


async def _checked_on_main_then_edited_on_x(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str]:
    """``main`` holds an entry review checked there; ``x``, cut after the check, edits it."""
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await _position(graph, entry, "main")
    await world.cut("x")
    await _edit(graph, entry, "x", _X_TITLE, "what x says about it now")
    await world.settle()
    return world, entry


def _label(claims: dict[str, dict[str, Any]], entry: str) -> dict[str, Any]:
    assert entry in claims, f"{entry} holds no position for this reader: {claims}"
    return claims[entry]["label"]


class TestAMarkBesideADeliveredEntry:
    async def test_says_it_was_set_on_another_text_where_the_line_reads_an_edit(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """``x`` reads ``main``'s position (its nearest) over the text ``x`` edited: the mark is of an earlier text."""
        _world, entry = await _checked_on_main_then_edited_on_x(tmp_path, graph)

        on_x = await delivered_claims(
            graph, project_id=PID, line=_line("x"), apply_branch_scope=True, entry_fqns=[entry],
        )
        on_main = await delivered_claims(
            graph, project_id=PID, line=_line("main"), apply_branch_scope=True, entry_fqns=[entry],
        )

        assert _label(on_x, entry)["of_earlier_text"] is True
        assert _label(on_main, entry)["of_earlier_text"] is False, "control: main reads the text it was checked on"

    async def test_a_screen_naming_entries_by_address_is_told_the_same(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """`entry_claims` (Most-read, Requirements) carries the listing's claim: the line reaches it whole."""
        _world, entry = await _checked_on_main_then_edited_on_x(tmp_path, graph)

        read = await entry_claims(graph, ClaimsAsked(
            project_id=PID, entry_fqns=[entry], line=_line("x"), apply_branch_scope=True, caller_user_id=AUTHOR,
        ))

        assert _label(read.claims, entry)["of_earlier_text"] is True

    async def test_a_reader_whose_reads_are_not_narrowed_reads_the_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control for the lever: with branch scope off every reader reads the default line's positions and
        every entry's head, whatever line it names."""
        _world, entry = await _checked_on_main_then_edited_on_x(tmp_path, graph)

        claims = await delivered_claims(
            graph, project_id=PID, line=_line("x"), apply_branch_scope=False, entry_fqns=[entry],
        )

        assert _label(claims, entry)["of_earlier_text"] is False


async def _declared_on_main_retitled_on_x(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str, str]:
    """``main`` holds an entry and the one an author declared supersedes it; ``x`` retitles both."""
    world, stale = await _main_with_an_entry(tmp_path, graph)
    newer = await _write(graph, _NEWER, "says it better")
    await world.settle()
    declared = await declare_supersession(graph, PID, stale, newer, "says it better", "2026-12-08T00:00:00+00:00")
    assert "error" not in declared, declared
    await world.cut("x")
    await _edit(graph, stale, "x", _X_TITLE)
    await _edit(graph, newer, "x", _NEWER_ON_X)
    await world.settle()
    return world, stale, newer


class TestTheMarksOfWhatASessionWasShown:
    async def test_name_the_marked_entry_and_what_replaces_it_by_the_line_s_titles(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _world, stale, _newer = await _declared_on_main_retitled_on_x(tmp_path, graph)

        on_x = await entry_marks(
            graph, project_id=PID, line=_line("x"), apply_branch_scope=True, entry_fqns=[stale],
            caller_user_id=AUTHOR,
        )

        assert [(m.title, [r.title for r in m.declared_replaced_by]) for m in on_x.marks] == [
            (_X_TITLE, [_NEWER_ON_X]),
        ], on_x

    async def test_on_main_by_the_heads(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        _world, stale, _newer = await _declared_on_main_retitled_on_x(tmp_path, graph)

        on_main = await entry_marks(
            graph, project_id=PID, line=_line("main"), apply_branch_scope=True, entry_fqns=[stale],
            caller_user_id=AUTHOR,
        )

        assert [(m.title, [r.title for r in m.declared_replaced_by]) for m in on_main.marks] == [
            (_HEAD_TITLE, [_NEWER]),
        ], on_main


def _titles(page_rows: list[dict[str, Any]], *keys: str) -> dict[str, tuple[str, ...]]:
    return {str(row["branch"]): tuple(str(row[key]) for key in keys) for row in page_rows}


class TestTheJournal:
    async def test_names_each_row_s_entry_by_the_title_its_line_reads(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _world, entry = await _checked_on_main_then_edited_on_x(tmp_path, graph)
        await _position(graph, entry, "x")

        page = await list_claim_deltas(graph, project_id=PID)

        assert _titles(page.rows, "entry_title") == {"main": (_HEAD_TITLE,), "x": (_X_TITLE,)}, page.rows

    async def test_a_row_whose_line_deleted_the_entry_names_the_text_the_deletion_was_made_over(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _checked_on_main_then_edited_on_x(tmp_path, graph)
        await _position(graph, entry, "x")
        receipt = await delete_knowledge(graph, PID, entry, AUTHOR, writer=visibility.WriterLine("x", REPO))
        assert receipt.get("deleted") is True, receipt
        await world.settle()

        page = await list_claim_deltas(graph, project_id=PID)

        assert _titles(page.rows, "entry_title") == {"main": (_HEAD_TITLE,), "x": (_X_TITLE,)}, page.rows

    async def test_a_verdict_not_applied_names_both_entries_by_the_titles_of_its_line(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _world, stale, newer = await _declared_on_main_retitled_on_x(tmp_path, graph)
        for branch in ("main", "x"):
            await _answered_pair(graph, branch, stale, newer)

        page = await list_proposals(graph, project_id=PID)

        assert _titles(page.rows, "entry_title", "other_entry_title") == {
            "main": (_HEAD_TITLE, _NEWER), "x": (_X_TITLE, _NEWER_ON_X),
        }, page.rows
        assert all("revised" not in key for row in page.rows for key in row), "the read's own columns stay off the wire"


async def _answered_pair(graph: Neo4jRepository, branch: str, entry: str, other: str) -> None:
    """A pair verdict answered on ``branch`` and not applied — PLANTED in the shape the record path leaves it (as the
    journal's volume test plants held ones): the read under test is the journal's, not the record path's."""
    await graph.query(
        "CREATE (r:ClaimReviewRequest:Entity {fqn: $fqn}) "
        "SET r.project_id = $pid, r.status = $answered, r.line_fqn = $line, r.entry_fqn = $entry, "
        "    r.other_entry_fqn = $other, r.task = 'pair', r.answer = $answer, r.application = '', "
        "    r.answered_at = '2026-12-08T00:00:00+00:00'",
        fqn=f"{PID}::claim-review/pair-{branch}", pid=PID, answered=REQUEST_ANSWERED,
        line=branch_fqn(PID, REPO, branch), entry=entry, other=other,
        answer=json.dumps({"form": "pair", "relation": "replaces"}),
    )

