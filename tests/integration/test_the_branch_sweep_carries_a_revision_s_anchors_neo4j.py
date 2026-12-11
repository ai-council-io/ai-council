"""The branch sweep carries a revision's anchors as it carries an entry's (ADR-233 BR-D1, BR-D4; BR-4.3b).

A revision stands on its lines by the same ``ANCHORED_IN`` an entry does, and the one visibility rule reads both. So
every road of the sweep that gives an entry's anchor its point, its commit, its incarnation or its end gives a
revision's the same: the point (``anchor_points.settle_anchor_points``, and the git-placed one, ``unplaced_work`` /
``place_anchors``), the commit of a pending anchor (``complete_anchors_for_repo``), the merge commit after a squash
(``reanchor_onto_merge_commit``), the re-admission onto a branch's new incarnation (``stale_anchors`` /
``readmit_anchors``), and the end of a deleted task's work and of a person's drafts (``discard_task_knowledge``,
``clear_all_draft_knowledge``).

The edits are the product's own — ``update_knowledge`` with the writer's line — over a real git history swept by
``sync_branches``.

Each case is on an input where a sweep that reads only ``(:KnowledgeEntry)-[:ANCHORED_IN]`` answers differently:

- an edit on a branch gets its point, so a branch cut from that branch after the edit reads it (no point: the edit
  counts for its own line only, and the descendant reads the text of ``main``);
- an edit of the head on its own line is placed at the edit, not by the reading of the tree its text before was
  written from (that reading places the new text at the old commit, and a branch cut in between reads the edit);
- a head edited before its point was settled leaves the reading of its text before with the revision that keeps it;
- a task's edit is completed with the branch's tip, so the branch reads it outside the task;
- a squash moves a revision onto the merge commit, and a returned branch re-admits it;
- a deleted task takes its revisions, and the revisions of the entries it takes; cleared drafts take theirs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD
from graph_service.domain import visibility
from graph_service.domain.anchor_points import (
    AnchorPlacement,
    place_anchors,
    settle_anchor_points,
    unplaced_work,
)
from graph_service.domain.anchors import (
    AnchorReadmission,
    BranchAnchor,
    complete_anchors_for_repo,
    discard_task_knowledge,
    readmit_anchors,
    reanchor_onto_merge_commit,
    stale_anchors,
)
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.knowledge import revisions
from graph_service.domain.knowledge.draft_entries import clear_all_draft_knowledge
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.uncommitted import STATE_READ, TreeState, record_written_over

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _commit,
    _content,
    _git,
    _hash,
    _repo,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

TASK = "task-0000-4242"
_EDIT = "corrected"


class _Lines(reader_world._World):  # noqa: SLF001 — the reader's world, with branches cut from branches
    """The reader's world, where a branch may be cut from another branch, and may vanish and come back."""

    def __init__(self, graph: Neo4jRepository, work: Path) -> None:
        super().__init__(graph, work)
        self.parents: dict[str, str] = {}

    async def sweep(self) -> None:
        main = _git(self.work, "rev-parse", "main")
        await sync_branches(
            self.graph, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=TIP_MOVE_FORWARD),
                *(
                    BranchSpec(
                        name=name, tip_sha=tip, parent=self.parents.get(name, "main"), parent_inferred=False,
                        tip_move=TIP_MOVE_FORWARD,
                    )
                    for name, tip in self.branches.items()
                ),
            ],
            merges=list(self.merges),
        )

    async def cut_from(self, name: str, parent: str) -> None:
        _git(self.work, "checkout", "-q", "-b", name, parent)
        self.branches[name] = _commit(self.work, f"{name}1")
        self.parents[name] = parent
        _git(self.work, "checkout", "-q", "main")
        await self.sweep()

    async def settle_points(self) -> None:
        """The point pass alone, past the wait for a reading — what ``settle`` runs before the forks."""
        await settle_anchor_points(
            self.graph, project_id=PID, repo_id=REPO, now=datetime.now(UTC) + timedelta(hours=1),
        )


async def _world(tmp_path: Path, graph: Neo4jRepository) -> _Lines:
    world = _Lines(graph, _repo(tmp_path))
    _commit(world.work, "c0")
    await world.sweep()
    return world


async def _write(graph: Neo4jRepository, title: str, branch: str = "main", task: str = "") -> str:
    written = await create_knowledge(
        graph, PID, "note", title, _ORIGINAL, author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="", task_id=task)],
    )
    assert isinstance(written, dict) and written.get("fqn"), written
    return str(written["fqn"])


async def _edit(graph: Neo4jRepository, entry: str, branch: str, *, task: str = "", content: str = _EDIT) -> dict:
    result = await update_knowledge(
        graph, PID, entry, content=content, author_ids=[AUTHOR],
        writer=visibility.WriterLine(branch=branch, repo_id=REPO, task_id=task),
    )
    assert isinstance(result, dict) and "error" not in result, result
    return result


async def _read_clean_tree(graph: Neo4jRepository, entry: str, head: str) -> None:
    """The writer's hook reports a clean tree at ``head`` — what it sends after a write (``knowledge-tree``)."""
    assert await record_written_over(
        graph, project_id=PID, entry_fqn=entry, tree=TreeState(state=STATE_READ, head=head),
    )


async def _anchors(graph: Neo4jRepository, text_fqn: str) -> list[dict]:
    rows = await graph.query(
        "MATCH (t {fqn: $fqn})-[a:ANCHORED_IN]->(b:Branch) "
        "RETURN b.name AS line, a.point_seq AS point, a.anchor_state AS state, a.commit_sha AS commit, "
        "coalesce(a.incarnation, '1') AS incarnation ORDER BY line",
        fqn=text_fqn,
    )
    return [dict(row) for row in rows]


async def _revisions_of(graph: Neo4jRepository, entry: str) -> list[str]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) RETURN r.fqn AS fqn "
        "ORDER BY r.revision",
        fqn=entry,
    )
    return [str(row["fqn"]) for row in rows]


async def _orphans(graph: Neo4jRepository) -> list[str]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision) WHERE NOT (r)-[:REVISION_OF]->(:KnowledgeEntry) RETURN r.fqn AS fqn",
    )
    return [str(row["fqn"]) for row in rows]


async def _read_on(world: _Lines, entry: str, branch: str, task: str = "") -> str | None:
    """The text a reader on ``branch`` (inside ``task``, when named) gets of ``entry``."""
    scope = await visibility.read_scope(
        world.graph, project_id=PID, line=visibility.ReaderLine(branch=branch, repo_id=REPO, task_id=task),
    )
    rows = await world.graph.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid, fqn: $fqn}) "
        f"WHERE {reader_world.text_seen(scope)} WITH DISTINCT k "
        f"WITH k, {reader_world.SELECTED_TEXT} AS text RETURN text.content AS content",
        pid=PID, fqn=entry, **scope.params(),
    )
    return str(rows[0]["content"]) if rows else None


class TestThePoint:
    async def test_an_edit_on_a_branch_is_placed_and_a_branch_cut_from_it_reads_it(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()

        edited = await _edit(graph, entry, "x")
        await world.settle()
        assert [a["point"] for a in await _anchors(graph, edited["revision"])] == [1], (
            "the edit on x is in x's first observation: the sweep gives it that point"
        )

        await world.cut_from("y", "x")
        await world.settle()
        assert await _content(graph, entry, "x") == _EDIT
        assert await _content(graph, entry, "y") == _EDIT, "y was cut from x after the edit"
        assert await _content(graph, entry, "main") == _ORIGINAL

    async def test_an_edited_head_is_placed_at_the_edit_not_by_the_reading_of_its_text_before(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Written over a clean tree at ``c0``, edited where no tree is read (the page, REST) two commits later."""
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await _read_clean_tree(graph, entry, _git(world.work, "rev-parse", "main"))
        await world.settle()
        await world.main_moves("c1")
        await world.cut("x")
        await world.main_moves("c2")

        await _edit(graph, entry, "main")
        await world.settle()

        assert await _content(graph, entry, "main") == _EDIT
        assert await _content(graph, entry, "x") == _ORIGINAL, (
            "x was cut before the edit; the reading of c0 described the text before it"
        )

    async def test_a_head_edited_before_its_point_leaves_its_reading_to_the_text_it_described(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await _read_clean_tree(graph, entry, _git(world.work, "rev-parse", "main"))
        await world.main_moves("c1")
        await world.cut("x")
        await world.main_moves("c2")

        await _edit(graph, entry, "main")
        [kept] = await _revisions_of(graph, entry)
        assert [a["point"] for a in await _anchors(graph, kept)] == [None], "the head had no point when it was copied"
        await world.settle()

        assert [a["point"] for a in await _anchors(graph, kept)] == [1], "c0 is main's first observation"
        assert await _content(graph, entry, "x") == _ORIGINAL
        assert await _content(graph, entry, "main") == _EDIT

    async def test_a_kept_text_over_a_head_the_journal_never_named_is_placed_by_git(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """A clean tree at an unpushed commit: the sweep lists the kept text with the head, and places what git
        proved."""
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        _git(world.work, "checkout", "-q", "main")
        unpushed = _commit(world.work, "unpushed")
        await _read_clean_tree(graph, entry, unpushed)
        await _edit(graph, entry, "main")
        [kept] = await _revisions_of(graph, entry)

        [line] = await unplaced_work(graph, project_id=PID, repo_id=REPO)
        assert line.branch == "main"
        assert [(w.over, w.entries) for w in line.works] == [(unpushed, (kept,))], (
            "the kept text carries the reading of the tree it was written over; the head's was cleared by the edit"
        )
        placed = await place_anchors(
            graph, project_id=PID, repo_id=REPO,
            placements=[AnchorPlacement(branch="main", over=unpushed, seq=1, sha=line.observations[0].sha,
                                        entries=(kept,))],
        )
        assert placed == 1
        assert [a["point"] for a in await _anchors(graph, kept)] == [1]


class TestTheCommit:
    async def test_a_task_s_edit_is_completed_and_read_outside_the_task(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        edited = await _edit(graph, entry, "x", task=TASK)
        assert await _read_on(world, entry, "x") == _ORIGINAL, "a task's pending edit is the task's alone"
        assert await _read_on(world, entry, "x", task=TASK) == _EDIT

        completed = await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)

        assert completed >= 1
        [anchor] = await _anchors(graph, edited["revision"])
        assert (anchor["state"], anchor["commit"]) == ("anchored", world.branches["x"])
        assert await _read_on(world, entry, "x") == _EDIT

    async def test_a_squash_moves_a_revision_onto_the_merge_commit(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        edited = await _edit(graph, entry, "x")
        await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
        await world.main_moves("squashed")
        merge_commit = _git(world.work, "rev-parse", "main")

        await reanchor_onto_merge_commit(
            graph, project_id=PID, repo_id=REPO, source="x", target="main", merge_commit_sha=merge_commit,
        )

        anchors = {a["line"]: a for a in await _anchors(graph, edited["revision"])}
        assert anchors["x"]["state"] == "dangling"
        assert (anchors["main"]["state"], anchors["main"]["commit"]) == ("anchored", merge_commit)
        assert anchors["main"]["point"] is not None, "the merge commit is in the tip the sweep just observed"


class TestTheIncarnation:
    async def test_a_returned_branch_re_admits_a_revision(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        edited = await _edit(graph, entry, "x")
        await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
        tip = world.branches.pop("x")
        await world.sweep()
        world.branches["x"] = tip
        await world.sweep()
        assert await _content(graph, entry, "x") == _ORIGINAL, "the new incarnation hides the stale anchor"

        stale = [s for s in await stale_anchors(graph, project_id=PID, repo_id=REPO) if s.branch == "x"]
        assert [s.entry_fqn for s in stale] == [edited["revision"]]
        result = await readmit_anchors(
            graph, project_id=PID, repo_id=REPO,
            anchors=[
                AnchorReadmission(
                    entry_fqn=s.entry_fqn, branch=s.branch, commit_sha=s.commit_sha,
                    from_incarnation=s.anchor_incarnation, to_incarnation=s.branch_incarnation,
                )
                for s in stale
            ],
        )

        assert result.readmitted == [(edited["revision"], "x")]
        assert await _content(graph, entry, "x") == _EDIT


class TestTheEnd:
    async def test_a_deleted_task_takes_its_revisions_and_those_of_its_entries(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        kept_entry = await _write(graph, "main's entry")
        await world.cut("x")
        await world.settle()
        task_entry = await _write(graph, "the task's entry", branch="x", task=TASK)
        on_main_s = await _edit(graph, kept_entry, "x", task=TASK)
        await _edit(graph, task_entry, "x", task=TASK)
        assert await _revisions_of(graph, task_entry), "the task's own entry kept its text before as a revision"

        discarded = await discard_task_knowledge(graph, TASK)

        assert discarded == 1
        assert await _hash(graph, kept_entry), "main's entry stays"
        assert on_main_s["revision"] not in await _revisions_of(graph, kept_entry), (
            "the task's edit of main's entry describes work that exists nowhere"
        )
        assert await _orphans(graph) == [], "the task's entry took its revisions with it"

    async def test_a_discarded_entry_takes_a_revision_of_it_that_is_not_the_task_s(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """A copy of the head carries the head's anchors, task included; a revision of the entry on another line —
        written here by the one writer, as no product road writes it today — does not, and still goes with it."""
        world = await _world(tmp_path, graph)
        await world.cut("x")
        await world.settle()
        task_entry = await _write(graph, "the task's entry", branch="x", task=TASK)
        [main] = await graph.query(
            "MATCH (b:Branch {project_id: $pid, name: 'main'}) RETURN b.fqn AS fqn, b.tip_seq AS seq", pid=PID,
        )
        assert await revisions.write_revision(
            graph, project_id=PID, entry_fqn=task_entry,
            source=revisions.LineText(
                anchors=(revisions.RevisionAnchor(
                    branch_fqn=str(main["fqn"]),
                    properties={"anchor_state": "anchored", "commit_sha": "", "task_id": "", "point_seq": 1},
                ),),
                based_on=(), title="t", content="on main", fmt="markdown", content_hash="0" * 64,
            ),
        ) is not None

        assert await discard_task_knowledge(graph, TASK) == 1
        assert await _orphans(graph) == []

    async def test_cleared_drafts_take_their_revisions(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """A draft keeps no revision (BR-D4); one written by the one writer must still not outlive it."""
        await _world(tmp_path, graph)
        draft = await create_knowledge(
            graph, PID, "note", "a draft", _ORIGINAL, author_ids=[AUTHOR], is_draft=True, draft_owner_id=AUTHOR,
            anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="")],
        )
        assert isinstance(draft, dict)
        fqn = str(draft["fqn"])
        assert await revisions.write_revision(
            graph, project_id=PID, entry_fqn=fqn, source=revisions.HeadText(await _hash(graph, fqn)),
        ) is not None

        cleared = await clear_all_draft_knowledge(graph, PID, AUTHOR)

        assert cleared["deleted_fqns"] == [fqn]
        assert await _orphans(graph) == []
