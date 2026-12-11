"""A supersession, a draft's promotion and a requirement's number answer for every line an entry is on
(ADR-233 BR-D4; BR-4.3c-2b-2).

The roads under test are the product's own: ``supersessions.declare_supersession``, the promotion of a machine draft
by ``knowledge.entries.update_knowledge`` and by the store by title (``create_knowledge``), and the number check of a
requirement (``rows._requirement_number_refusal``), with the writer's line, over a real git history swept and settled
by the sweep's own passes. Edits are revisions.

Each case is on an input where the road that reads or changes the head alone answers differently:

- a supersession marks both entries for every line they are on, and keeps no revision: declared from a line the heads
  are not on, it is refused and no edge is written;
- a machine draft reviewed from another line is that line's revision: the head stays the draft of its own line, so
  its stamp stays and no draft text is captured;
- a requirement's number is the project's, deleted or not, on any line: a branch's revision that renamed an entry to
  a number holds that number for every writer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.write_scope import SeenFrom
from graph_service.domain.supersessions import declare_supersession

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _content,
    _hash,
    _main_with_an_entry,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

_DECLARED_AT = "2026-12-07T09:00:00+00:00"


def _from(branch: str) -> visibility.WriterLine:
    return visibility.WriterLine(branch=branch, repo_id=REPO)


async def _declare(graph: Neo4jRepository, old: str, new: str, branch: str) -> dict:
    return await declare_supersession(graph, PID, old, new, "the new one measured it", _DECLARED_AT, _from(branch))


async def _edges(graph: Neo4jRepository) -> int:
    rows = await graph.query("MATCH (:KnowledgeEntry)-[c:CONTRADICTS]->(:KnowledgeEntry) RETURN count(c) AS n")
    return int(rows[0]["n"])


class TestASupersession:
    async def test_from_a_line_the_entries_are_not_on_is_refused_and_writes_no_edge(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, old = await _main_with_an_entry(tmp_path, graph)
        new = await _write(graph, "the newer entry", "the newer text")
        await world.settle()
        await world.cut("x")

        refused = await _declare(graph, old, new, "x")

        assert refused.get("precondition") == "not_on_your_branch", refused
        assert "delete" in refused["error"], "the refusal names what a branch can do instead"
        assert await _edges(graph) == 0, "a branch marked entries every other line reads"

    async def test_over_an_entry_of_the_parent_line_from_the_branch_that_wrote_the_new_one_is_refused(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The newer entry stands on the branch, the older on main: the older one's mark would reach main."""
        world, old = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        new = await _write(graph, "the newer entry", "the newer text", branch="x")
        await world.settle()

        refused = await _declare(graph, old, new, "x")

        assert refused.get("precondition") == "not_on_your_branch", refused
        assert await _edges(graph) == 0

    async def test_on_the_line_both_entries_stand_on_is_declared(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, old = await _main_with_an_entry(tmp_path, graph)
        new = await _write(graph, "the newer entry", "the newer text")
        await world.settle()
        await world.cut("x")

        declared = await _declare(graph, old, new, "main")

        assert declared.get("declared") is True, declared
        assert await _edges(graph) == 1


async def _machine_draft(graph: Neo4jRepository, title: str = "a captured change") -> str:
    written = await create_knowledge(
        graph, PID, "changelog", title, "what the machine wrote", author_ids=[AUTHOR],
        layer=EntryLayer(provisional=True), provenance_source="mr", work_ref="mr:7",
        anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
    )
    assert written.get("fqn"), written
    return str(written["fqn"])


async def _draft_state(graph: Neo4jRepository, entry: str) -> tuple[bool, int]:
    """Whether the head still carries its draft stamp, and how many draft texts were captured."""
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "RETURN k.provisional_until IS NOT NULL AS stamped, COUNT { (k)-[:PROMOTED_FROM]->() } AS captured",
        fqn=entry,
    )
    return bool(rows[0]["stamped"]), int(rows[0]["captured"])


class TestAPromotion:
    async def test_by_a_review_from_another_line_leaves_the_head_a_draft(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        draft = await _machine_draft(graph)
        await world.settle()
        await world.cut("x")

        reviewed = await update_knowledge(
            graph, PID, draft, content="what the author stands behind", author_ids=[AUTHOR],
            expected_content_hash=await _hash(graph, draft), writer=_from("x"),
        )

        assert str(reviewed.get("revision") or "").startswith(f"{draft}@"), reviewed
        assert "promoted_from_provisional" not in reviewed, reviewed
        assert await _draft_state(graph, draft) == (True, 0), "a branch's review promoted main's draft"
        assert await _content(graph, draft, "x") == "what the author stands behind"

    async def test_by_a_store_by_title_from_another_line_leaves_the_head_a_draft(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        draft = await _machine_draft(graph)
        await world.settle()
        await world.cut("x")

        stored = await create_knowledge(
            graph, PID, "changelog", "a captured change", "what the author stands behind", author_ids=[AUTHOR],
            upsert_by_title=SeenFrom(_from("x")), anchors=[BranchAnchor(repo_id=REPO, branch="x", commit_sha="")],
        )

        assert stored.get("fqn") == draft and stored.get("revision"), stored
        assert "promoted_from_provisional" not in stored, stored
        assert await _draft_state(graph, draft) == (True, 0)

    async def test_by_a_review_on_its_own_line_promotes_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control: the head takes this review, so the draft is promoted as before revisions."""
        world, _ = await _main_with_an_entry(tmp_path, graph)
        draft = await _machine_draft(graph)
        await world.settle()

        reviewed = await update_knowledge(
            graph, PID, draft, content="what the author stands behind", author_ids=[AUTHOR],
            expected_content_hash=await _hash(graph, draft), writer=_from("main"),
        )

        assert reviewed.get("promoted_from_provisional") is True, reviewed
        assert await _draft_state(graph, draft) == (False, 1)


async def _requirement(graph: Neo4jRepository, title: str) -> dict:
    return await create_knowledge(
        graph, PID, "note", title, f"{title} — what it asks", tags=["requirement"], author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
    )


class TestARequirementNumber:
    async def test_taken_by_a_branch_s_revision_is_refused_on_main(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        first = str((await _requirement(graph, "REQ-1 the first"))["fqn"])
        await world.settle()
        await world.cut("x")
        renamed = await update_knowledge(
            graph, PID, first, title="REQ-7 the first, renumbered on x", author_ids=[AUTHOR], writer=_from("x"),
        )
        assert renamed.get("revision"), renamed

        refused = await _requirement(graph, "REQ-7 another one")

        assert refused.get("already_exists") == "requirement_number", refused
        assert refused.get("held_by") == first, refused
        assert "the first, renumbered" not in refused["error"], "a branch's title reached a writer on main"

    async def test_held_by_an_entry_s_own_revision_does_not_refuse_that_entry(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control: the number a branch gave an entry is that entry's to take on main too."""
        world, _ = await _main_with_an_entry(tmp_path, graph)
        first = str((await _requirement(graph, "REQ-1 the first"))["fqn"])
        await world.settle()
        await world.cut("x")
        await update_knowledge(graph, PID, first, title="REQ-7 renumbered on x", author_ids=[AUTHOR], writer=_from("x"))

        on_main = await update_knowledge(
            graph, PID, first, title="REQ-7 renumbered on main", author_ids=[AUTHOR], writer=_from("main"),
        )

        assert "error" not in on_main, on_main


async def test_the_line_is_what_refuses(
    graph: Neo4jRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the refusal above: with no view of the writer's line (the road before BR-4.3c-2b-2) the same
    declaration is written."""
    world, old = await _main_with_an_entry(tmp_path, graph)
    new = await _write(graph, "the newer entry", "the newer text")
    await world.cut("x")

    async def _no_view(*_args: object) -> None:
        return None

    monkeypatch.setattr(line_edits, "line_view", _no_view)

    assert (await _declare(graph, old, new, "x")).get("declared") is True
