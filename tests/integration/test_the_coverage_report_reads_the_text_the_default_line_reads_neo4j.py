"""The requirement coverage report reads, of an entry with revisions, the text the project's default line reads
(ADR-233 BR-D5; BR-4.4e).

The report is the project's and carries no reader's line (`GetRequirementCoverageRequest` names the project only), so
it reads every entry's head — and a head is the text of every line until a branch edits the entry. With revisions an
edit made on a branch stays that branch's text; once the branch is merged, the default line reads it, while the head
still holds the text before. A report that kept reading heads would answer, after the merge, with a requirement's old
status, an item's old numbers, and an item the merged branch deleted.

The texts are written by the product's edit (`update_knowledge` / `delete_knowledge` on the writer's line, with
) over a real git history swept and settled by
the branch sweep's own passes. Each case runs on an input where the head answers differently; the controls are the
same worlds before the merge, where the default line still reads the head.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.requirement_coverage import CoverageReport, coverage_for

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _commit,
    _repo,
    _World,
)
from tests.integration.test_the_review_sweep_takes_the_text_of_each_line_neo4j import _seen_hash

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _entry(graph: Neo4jRepository, title: str, content: str, tags: list[str]) -> str:
    written = await create_knowledge(
        graph, PID, "note", title, content, tags=tags, author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
    )
    assert isinstance(written, dict) and written.get("fqn"), written
    return str(written["fqn"])


async def _a_spec(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str, str]:
    """``main`` with one requirement, not built yet, and one open item that closes it; ``x`` cut from ``main``."""
    world = _World(graph, _repo(tmp_path))
    _commit(world.work, "c0")
    await world.sweep()
    requirement = await _entry(
        graph, "R-T-01 · the requirement", "what is required", ["requirement", "not-implemented"],
    )
    item = await _entry(graph, "T-1 · the item", "the work\n\n- Требования: R-T-01.\n", ["tracker-item", "status-open"])
    await world.settle()
    await world.cut("x")
    return world, requirement, item


async def _edit_on(
    graph: Neo4jRepository, world: _World, entry: str, branch: str,
    *, content: str | None = None, tags: list[str] | None = None,
) -> None:
    edited = await update_knowledge(
        graph, PID, entry, content=content, tags=tags, author_ids=[AUTHOR],
        expected_content_hash=await _seen_hash(graph, entry, branch),
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(edited, dict) and edited.get("revision"), edited
    await world.settle()


async def _delete_on(graph: Neo4jRepository, world: _World, entry: str, branch: str) -> None:
    receipt = await delete_knowledge(
        graph, PID, entry, AUTHOR, writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert receipt.get("deleted") is True, receipt
    await world.settle()


def _items_of(report: CoverageReport) -> dict[str, tuple[str, ...]]:
    """Requirement number → the titles of the items naming it."""
    return {r.id: tuple(i.title for i in r.items) for r in report.requirements}


def _status_of(report: CoverageReport, number: str) -> str:
    return next(r.status for r in report.requirements if r.id == number)


class TestARequirementEditedOnAMergedBranch:
    async def test_its_status_is_the_one_the_default_line_reads(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, requirement, _item = await _a_spec(tmp_path, graph)
        await _edit_on(graph, world, requirement, "x", tags=["requirement", "implemented"])
        assert _status_of(await coverage_for(graph, PID), "R-T-01") == "not-implemented", (
            "the control: before the merge the default line reads the head"
        )

        await world.merge("x")
        await world.settle()

        assert _status_of(await coverage_for(graph, PID), "R-T-01") == "implemented"


class TestAnItemEditedOnAMergedBranch:
    async def test_it_names_the_numbers_of_the_text_the_default_line_reads(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _requirement, item = await _a_spec(tmp_path, graph)
        await _entry(graph, "R-T-02 · another requirement", "also required", ["requirement", "not-implemented"])
        await world.settle()
        await _edit_on(graph, world, item, "x", content="the work, moved\n\n- Требования: R-T-02.\n")
        before = _items_of(await coverage_for(graph, PID))
        assert before == {"R-T-01": ("T-1 · the item",), "R-T-02": ()}, f"the control, before the merge: {before}"

        await world.merge("x")
        await world.settle()

        assert _items_of(await coverage_for(graph, PID)) == {"R-T-01": (), "R-T-02": ("T-1 · the item",)}

    async def test_an_item_whose_head_names_nothing_is_read_by_the_text_that_does(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The head names no number, so the read of heads leaves it out before any text is chosen."""
        world, _requirement, _item = await _a_spec(tmp_path, graph)
        later = await _entry(graph, "T-2 · a plan", "nothing closed yet", ["tracker-item", "status-open"])
        await world.settle()
        await _edit_on(graph, world, later, "x", content="now it closes one\n\n- Требования: R-T-01.\n")
        await world.merge("x")
        await world.settle()

        assert _items_of(await coverage_for(graph, PID))["R-T-01"] == ("T-1 · the item", "T-2 · a plan")


class TestAnItemDeletedOnAMergedBranch:
    async def test_it_closes_nothing_on_the_default_line(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _requirement, item = await _a_spec(tmp_path, graph)
        await _delete_on(graph, world, item, "x")
        assert _items_of(await coverage_for(graph, PID)) == {"R-T-01": ("T-1 · the item",)}, (
            "the control: before the merge the default line reads the head"
        )

        await world.merge("x")
        await world.settle()

        report = await coverage_for(graph, PID)
        assert _items_of(report) == {"R-T-01": ()}
        assert report.breaks()["unnamed"] == ["R-T-01"]


class TestAMachineDraftReviewedOnABranch:
    """A machine draft's stamp is its head's (BR-4.3c-2b-2): a branch's revision of it is no draft. The stamp is
    PLANTED on the head after ``x``'s edit, as a draft reviewed from a branch keeps it."""

    async def test_it_closes_nothing_until_the_branch_is_merged(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _requirement, _item = await _a_spec(tmp_path, graph)
        draft = await _entry(graph, "T-3 · a draft", "machine words\n\n- Требования: R-T-01.\n", ["tracker-item"])
        await world.settle()
        await _edit_on(graph, world, draft, "x", content="reviewed\n\n- Требования: R-T-01.\n")
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.provisional_until = '2999-01-01T00:00:00+00:00'", fqn=draft,
        )
        assert _items_of(await coverage_for(graph, PID))["R-T-01"] == ("T-1 · the item",), (
            "the default line reads the draft's head, which is no knowledge yet"
        )

        await world.merge("x")
        await world.settle()

        assert _items_of(await coverage_for(graph, PID))["R-T-01"] == ("T-1 · the item", "T-3 · a draft")
