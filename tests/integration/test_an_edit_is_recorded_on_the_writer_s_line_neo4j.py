"""An edit of an existing entry is recorded on the writer's line (ADR-233 BR-D3, BR-D4; BR-4.3).

The road under test is the product's own: ``knowledge.entries.update_knowledge`` with the writer's line, and the
store by title that writes through it. The edit is read back by the one choice every reader makes
(``revision_select``, spliced as the BR-4.2 test splices it), over a real git history swept and settled by the
sweep's own passes. Edits are revisions.

Each case is on an input where the edit-in-place it replaces answers differently:

- scenario 2: an edit on ``main`` after a branch was cut — the branch keeps its fork's text, ``main`` reads the edit
  (edited in place, the branch would read the edit);
- scenario 3: an edit from a branch stays on the branch until it is merged (in place, ``main`` would read it);
- an edit from a line cut before the head moved is written on that line — the line reads the entry through the
  revision the edit left, so it sees the entry it edits;
- ``expected_content_hash`` is judged against the text the writer's line sees, not the head;
- the head's anchor on another line is left to the revision: that line keeps its text;
- a store by title from a branch over ``main``'s entry is that branch's revision;
- a draft is edited only from its own line.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from ai_council_proto.ai_council.graph.v1 import UpdateKnowledgeRequest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.write_scope import SeenFrom
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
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


def _from(branch: str) -> visibility.WriterLine:
    return visibility.WriterLine(branch=branch, repo_id=REPO)


class _NoAudit:
    """The audit emitter the servicer is given: the refusal this test is about is raised before any row."""

    async def emit(self, **_row: object) -> None:
        return None


async def _servicer_edit(servicer: GraphServiceImpl, entry: str, branch: str) -> None:
    """An edit of ``entry`` from ``branch`` through the servicer — the road a writer outside the graph takes."""
    await servicer.update_knowledge(UpdateKnowledgeRequest(
        project_id=PID, fqn=entry, content="rewritten through the servicer",
        author_ids=json.dumps([AUTHOR]), branch=branch, repo_id=REPO,
    ))


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str, expected: str = "") -> dict:
    result = await update_knowledge(
        graph, PID, entry, content=content, author_ids=[AUTHOR], expected_content_hash=expected,
        writer=_from(branch),
    )
    assert isinstance(result, dict)
    return result


async def _head(graph: Neo4jRepository, entry: str) -> dict:
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "RETURN k.content AS content, k.content_hash AS hash, k.based_on AS based_on, "
        "[(k)-[:ANCHORED_IN]->(b:Branch) | b.name] AS lines",
        fqn=entry,
    )
    return dict(rows[0])


async def _revisions(graph: Neo4jRepository, entry: str) -> list[dict]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
        "RETURN r.fqn AS fqn, r.content AS content, r.content_hash AS hash, r.based_on AS based_on, "
        "[(r)-[a:ANCHORED_IN]->(b:Branch) | {line: b.name, point: a.point_seq}] AS anchors ORDER BY r.revision",
        fqn=entry,
    )
    return [dict(row) for row in rows]


class TestAnEditOnTheEntrysOwnLine:
    async def test_a_branch_cut_before_it_keeps_the_text_of_its_fork(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Scenario 2, written by the product: the head takes the edit, its text before is kept with its point."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await world.main_moves("c1")

        result = await _edit(graph, entry, "main", "corrected on main", expected=before)
        await world.settle()

        assert "error" not in result and "revision" not in result, result
        assert await _content(graph, entry, "main") == "corrected on main"
        assert await _content(graph, entry, "x") == _ORIGINAL
        head = await _head(graph, entry)
        assert head["content"] == "corrected on main" and json.loads(head["based_on"]) == [before]
        kept = await _revisions(graph, entry)
        assert [r["content"] for r in kept] == [_ORIGINAL]
        assert kept[0]["anchors"] == [{"line": "main", "point": 1}], "the text before keeps the point it had"

    async def test_its_anchor_on_another_line_is_left_to_the_text_that_line_had(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The head's anchor on ``y`` would carry the edit there; it goes to the revision, and ``y`` keeps its text."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        written = await anchor_entry(
            graph, project_id=PID, entry_fqn=entry, anchors=[BranchAnchor(repo_id=REPO, branch="y", commit_sha="")],
        )
        assert written.written == 1
        await world.settle()
        assert await _content(graph, entry, "y") == _ORIGINAL

        await _edit(graph, entry, "main", "corrected on main")
        await world.settle()

        assert (await _head(graph, entry))["lines"] == ["main"]
        assert await _content(graph, entry, "y") == _ORIGINAL
        assert await _content(graph, entry, "main") == "corrected on main"


class TestAnEditFromABranch:
    async def test_from_a_line_cut_before_the_head_moved_is_written_on_that_line(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The line reads the entry through the revision main's edit left, so it sees the entry and edits it.

        Judging by the head's anchors refused this edit — "lives on branch 'main', which a writer on branch 'x'
        does not see" — and the head had moved past the fork (BR-4.8a).
        """
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await world.main_moves("c1")
        await _edit(graph, entry, "main", "corrected on main", expected=before)
        await world.settle()

        result = await _edit(graph, entry, "x", "edited on x")

        assert "error" not in result and str(result.get("revision", "")).startswith(f"{entry}@"), result
        assert (await _head(graph, entry))["content"] == "corrected on main", "the head is not touched"
        assert await _content(graph, entry, "x") == "edited on x"
        assert await _content(graph, entry, "main") == "corrected on main"

    async def test_the_servicer_lets_that_edit_through_and_a_sibling_s_own_entry_still_refused(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The servicer's refusal is the one a writer meets, and it judged the head's anchors (BR-4.8a).

        The line that reads the entry through the revision is let through; an entry that lives on a sibling line,
        not on any line this writer reaches, keeps the refusal BR-1.2 promises.
        """
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await world.cut("sibling")
        theirs = await _write(graph, "the sibling's entry", "the sibling's text", "sibling")
        await world.main_moves("c1")
        await _edit(graph, entry, "main", "corrected on main", expected=before)
        await world.settle()
        servicer = GraphServiceImpl(repository=graph, audit=_NoAudit())  # type: ignore[arg-type]

        await _servicer_edit(servicer, entry, "x")

        assert await _content(graph, entry, "x") == "rewritten through the servicer"
        assert (await _head(graph, entry))["content"] == "corrected on main", "the head is not touched"
        with pytest.raises(GRPCError) as refused:
            await _servicer_edit(servicer, theirs, "x")
        assert refused.value.status is Status.FAILED_PRECONDITION
        assert "does not see" in str(refused.value.message), refused.value.message
        assert await _content(graph, theirs, "sibling") == "the sibling's text", "the refused entry is whole"

    async def test_a_store_by_title_from_that_line_is_that_entry(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The lookup by title judged the head's anchors too: it would write a second entry beside the one it read."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")
        await world.main_moves("c1")
        await _edit(graph, entry, "main", "corrected on main", expected=before)
        await world.settle()

        stored = await create_knowledge(
            graph, PID, "note", "the entry", "stored by title on x", author_ids=[AUTHOR],
            anchors=[BranchAnchor(repo_id=REPO, branch="x", commit_sha="")], upsert_by_title=SeenFrom(_from("x")),
        )

        assert stored.get("upserted") is True, stored
        assert stored.get("fqn") == entry, "the namesake it reads is the entry, not a second one"
        assert await _content(graph, entry, "x") == "stored by title on x"
        assert (await _head(graph, entry))["content"] == "corrected on main", "the head is not touched"

    async def test_stays_on_the_branch_until_it_is_merged(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """Scenario 3, written by the product."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        before = await _hash(graph, entry)
        await world.cut("x")

        result = await _edit(graph, entry, "x", "edited on x", expected=before)
        await world.settle()

        assert str(result.get("revision", "")).startswith(f"{entry}@"), result
        assert (await _head(graph, entry))["content"] == _ORIGINAL, "the head is not touched"
        assert await _content(graph, entry, "x") == "edited on x"
        assert await _content(graph, entry, "main") == _ORIGINAL
        line = (await _revisions(graph, entry))[-1]
        assert json.loads(line["based_on"]) == [before]
        assert [a["line"] for a in line["anchors"]] == ["x"]

        await world.merge("x")
        await world.settle()
        assert await _content(graph, entry, "main") == "edited on x"

    async def test_its_expected_hash_is_the_text_its_line_sees(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        head_hash = await _hash(graph, entry)
        await world.cut("x")
        first = await _edit(graph, entry, "x", "edited on x")
        await world.settle()

        stale = await _edit(graph, entry, "x", "again", expected=head_hash)
        assert stale.get("conflict") == "content_hash_mismatch", stale
        assert stale.get("current_content_hash") == first["content_hash"]

        second = await _edit(graph, entry, "x", "again", expected=str(first["content_hash"]))
        await world.settle()
        assert "error" not in second, second
        assert await _content(graph, entry, "x") == "again"
        assert json.loads((await _revisions(graph, entry))[-1]["based_on"]) == [first["content_hash"]]
        # main never saw the branch's text: its hash is still the head's.
        assert "error" not in await _edit(graph, entry, "main", "on main", expected=head_hash)

    async def test_a_store_by_title_over_main_s_entry_is_the_branch_s_revision(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")

        stored = await create_knowledge(
            graph, PID, "note", "the entry", "stored again on x", author_ids=[AUTHOR],
            anchors=[BranchAnchor(repo_id=REPO, branch="x", commit_sha="")], upsert_by_title=SeenFrom(_from("x")),
        )
        await world.settle()

        assert stored.get("fqn") == entry and stored.get("upserted"), stored
        assert (await _head(graph, entry))["content"] == _ORIGINAL
        assert await _content(graph, entry, "x") == "stored again on x"
        assert await _content(graph, entry, "main") == _ORIGINAL

    async def test_a_draft_of_another_line_is_refused_and_left_whole(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _ = await _main_with_an_entry(tmp_path, graph)
        draft = await create_knowledge(
            graph, PID, "note", "a draft", "draft text", author_ids=[AUTHOR], is_draft=True, draft_owner_id=AUTHOR,
            anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
        )
        await world.cut("x")
        await world.settle()

        refused = await _edit(graph, str(draft["fqn"]), "x", "edited from x")
        assert refused.get("precondition") == "draft_of_another_line", refused
        assert (await _head(graph, str(draft["fqn"])))["content"] == "draft text"
        assert await _revisions(graph, str(draft["fqn"])) == []

        own = await _edit(graph, str(draft["fqn"]), "main", "edited on its line")
        assert "error" not in own, own
        assert await _revisions(graph, str(draft["fqn"])) == [], "a draft keeps no revisions (BR-D4)"

