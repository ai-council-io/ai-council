"""Two branches edit one entry and both are merged: the pass raises one pair task about the two texts, by identity
(ADR-233 BR-D5; BR-4.6b-2a).

The roads under test are the product's own: the edits through ``knowledge.entries.update_knowledge`` from each
branch's line, the review's pass (`claim_reviews.sweep_claim_reviews`, then the step that asks about conflicting
texts, `claim_revision_conflicts.raise_revision_conflicts`, as `claim_review_rpcs.sweep_claim_reviews` runs them),
and the lease a run takes (`claim_review_queue.lease_claim_reviews`). The branch graph, forks, merges and points come
from a real git history swept and settled by the sweep's own passes. Edits are revisions.

Each case is on an input where the old code answers differently:

- a line that reads a conflict gets exactly one pair task about it — the text it reads and the rival's address and
  hash — and a pass that finds the same conflict raises nothing new (the old code raised none: no vector index named
  the two, they are one entry);
- the lines each branch reads, where nothing conflicts, get none;
- an edit based on both texts ends the conflict, and the pass closes the task with its cause (the old code had no
  task to close);
- the rival may be the head — main's own edit, made after the branch was cut — and is then named by the head's own
  address, ``<entry>@head`` (BR-4.6b-2b-1: the entry's address reads the winner);
- a run leases the task (the old queue closed it as «the other entry of the pair is no longer reviewable»: the
  rival's address is no entry), and the reviewer is told the rival text — its title and hash — not the text the line
  reads;
- the queue weighs a task's material by the text the line reads and the rival text (the old weight read the rival's
  address as no entry, or — a head rival — the line's text a second time);
- control: a branch that edited the text the other merge produced is in no conflict, and no task is raised.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain import claim_revision_conflicts, visibility
from graph_service.domain.anchors import complete_anchors_for_repo
from graph_service.domain.claim_review_queue import LINE_DUE_CYPHER, _line_due_params, lease_claim_reviews
from graph_service.domain.claim_reviews import RequestSpec, SweepReport, request_fqn, sweep_claim_reviews
from graph_service.domain.knowledge import revisions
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
)
from tests.integration.test_the_review_sweep_takes_the_text_of_each_line_neo4j import _lines_are_worked_on

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

    from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import _World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

CONFLICT = claim_revision_conflicts.REASON_REVISION_CONFLICT


async def _edit(graph: Neo4jRepository, entry: str, branch: str, content: str, title: str = "") -> None:
    result = await update_knowledge(
        graph, PID, entry, content=content, title=title or None, author_ids=[AUTHOR],
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(result, dict) and "error" not in result, result


async def _revision_of(graph: Neo4jRepository, entry: str, content: str) -> dict[str, Any]:
    rows = await graph.query(
        "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) WHERE r.content = $content "
        "RETURN r.fqn AS fqn, r.content_hash AS hash",
        fqn=entry, content=content,
    )
    assert len(rows) == 1, rows
    return dict(rows[0])


async def _pass(graph: Neo4jRepository) -> SweepReport:
    """One review pass as the RPC runs it: the sweep, then the step that asks about conflicting texts."""
    await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
    await _lines_are_worked_on(graph)
    report = await sweep_claim_reviews(
        graph, project_id=PID, quiet_window=timedelta(0), code_quiet_window=timedelta(0),
        now=datetime.now(UTC) + timedelta(hours=1),
    )
    await claim_revision_conflicts.raise_revision_conflicts(
        graph, project_id=PID, report=report, quiet_window=timedelta(0),
    )
    return report


async def _conflict_tasks(graph: Neo4jRepository, status: str = "pending") -> list[dict[str, Any]]:
    rows = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE $reason IN coalesce(r.reasons, []) "
        "AND r.status = $status MATCH (b:Branch {fqn: r.line_fqn}) "
        "RETURN r.fqn AS fqn, b.name AS line, r.task AS task, r.entry_fqn AS entry, r.entry_hash AS entry_hash, "
        "r.other_entry_fqn AS other, r.line_fqn AS line_fqn, coalesce(r.cause, '') AS cause "
        "ORDER BY line, other",
        pid=PID, reason=CONFLICT, status=status,
    )
    return [dict(r) for r in rows]


def _key(task: dict[str, Any], rival_hash: str) -> str:
    """The request a conflict between the task's text and a rival text of hash ``rival_hash`` is: the key holds both
    texts (the request stores the rival's address, its hash only in the key)."""
    return request_fqn(PID, RequestSpec(
        entry_fqn=task["entry"], line_fqn=task["line_fqn"], incarnation="1", entry_hash=task["entry_hash"],
        code_signature="", reasons=(CONFLICT,), not_before="", task=KNOWLEDGE_REVIEW_TASK_PAIR,
        other_entry_fqn=task["other"], other_entry_hash=rival_hash,
    ))


async def _two_branches_edit_and_merge(world: _World, entry: str) -> None:
    """y and z both edit the entry's text on main; z writes first, y is merged first — the later merge wins."""
    await world.cut("y")
    await world.cut("z")
    await _edit(world.graph, entry, "z", "edited on z")
    await _edit(world.graph, entry, "y", "edited on y", title="the entry as y names it")
    await world.merge("y")
    await world.merge("z")
    await world.settle()


class TestAConflictGoesToReview:
    async def test_the_line_that_reads_it_gets_one_pair_task_about_the_two_texts(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        on_y = await _revision_of(graph, entry, "edited on y")
        on_z = await _revision_of(graph, entry, "edited on z")

        report = await _pass(graph)

        tasks = await _conflict_tasks(graph)
        assert [(t["line"], t["task"], t["entry"], t["entry_hash"], t["other"]) for t in tasks] == [
            ("main", KNOWLEDGE_REVIEW_TASK_PAIR, entry, on_z["hash"], on_y["fqn"]),
        ], tasks
        assert tasks[0]["fqn"] == _key(tasks[0], on_y["hash"]), "the key holds the rival's text"
        assert report.found.get(CONFLICT) == 1, report.found

    async def test_a_pass_that_finds_the_same_conflict_raises_nothing_new(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        await _pass(graph)
        first = await _conflict_tasks(graph)
        assert len(first) == 1, "the input: a standing task"

        again = await _pass(graph)

        assert await _conflict_tasks(graph) == first, "the same conflict is the same request"
        assert (again.raised, again.already) == (0, 1), (again.raised, again.already)

    async def test_the_rival_may_be_the_head_and_is_then_named_by_the_head_s_address(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """y is cut, main edits its own text after, y is merged last: y's text is read, main's head is the rival."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await _edit(graph, entry, "y", "edited on y")
        await world.main_moves("c-main-edit")
        await _edit(graph, entry, "main", "edited on main")
        await world.merge("y")
        await world.settle()
        read = await get_knowledge(graph, PID, entry, line=visibility.ReaderLine(branch="main", repo_id=REPO))
        head = revisions.head_text_address(entry)
        assert (read["content"], read.get("revision_conflict")) == ("edited on y", head), "the input: head is rival"

        await _pass(graph)

        on_y = await _revision_of(graph, entry, "edited on y")
        tasks = await _conflict_tasks(graph)
        assert [(t["line"], t["entry_hash"], t["other"]) for t in tasks] == [("main", on_y["hash"], head)], tasks
        assert tasks[0]["fqn"] == _key(tasks[0], await _hash(graph, entry)), "the rival is the head's text"

    async def test_control_an_edit_of_the_merged_text_raises_none(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await _edit(graph, entry, "y", "edited on y")
        await world.merge("y")
        await world.settle()
        await world.cut("z")
        await _edit(graph, entry, "z", "edited on z, over y's")
        await world.merge("z")
        await world.settle()

        report = await _pass(graph)

        assert await _conflict_tasks(graph) == []
        assert CONFLICT not in report.found


    async def test_a_deletion_on_a_branch_is_no_text_to_compare(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """y deletes the entry, z edits it, both merged — z merged last, so main reads z's edit against y's deletion:
        a deletion is not asked about (the module says so), and nothing is raised."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("y")
        await world.cut("z")
        on_y = visibility.WriterLine(branch="y", repo_id=REPO)
        receipt = await delete_knowledge(graph, PID, entry, AUTHOR, writer=on_y)
        assert receipt.get("deleted") is True, receipt
        await _edit(graph, entry, "z", "edited on z")
        await world.merge("y")
        await world.merge("z")
        await world.settle()
        read = await get_knowledge(graph, PID, entry, line=visibility.ReaderLine(branch="main", repo_id=REPO))
        assert read["content"] == "edited on z" and read.get("revision_conflict"), "the input: a deletion is the rival"

        await _pass(graph)

        assert await _conflict_tasks(graph) == []


class TestAnEditFromBothEndsTheTask:
    async def test_the_pass_closes_it_with_its_cause(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        await _pass(graph)
        raised = await _conflict_tasks(graph)
        assert len(raised) == 1, "the input: a standing task"

        await world.main_moves("c-resolve")
        await _edit(graph, entry, "main", "both, reconciled")
        await world.settle()
        report = await _pass(graph)

        assert await _conflict_tasks(graph) == []
        closed = await _conflict_tasks(graph, status="obsolete")
        assert [t["fqn"] for t in closed] == [raised[0]["fqn"]], closed
        assert closed[0]["cause"] == claim_revision_conflicts.CAUSE_CONFLICT_ENDED, closed
        assert report.closed >= 1


class TestARunLeasesIt:
    @pytest.mark.parametrize("head", [False, True], ids=["a-branch-s-text", "the-head"])
    async def test_the_reviewer_is_told_the_rival_text(
        self, graph: Neo4jRepository, tmp_path: Path, head: bool,  # noqa: FBT001 — the parameter
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        if head:
            await world.cut("y")
            await _edit(graph, entry, "y", "edited on y", title="the entry as y names it")
            await world.main_moves("c-main-edit")
            await _edit(graph, entry, "main", "edited on main", title="the entry as main names it")
            await world.merge("y")
            await world.settle()
        else:
            await _two_branches_edit_and_merge(world, entry)
        await _pass(graph)
        task = (await _conflict_tasks(graph))[0]
        rival_hash = await _hash(graph, entry) if head else (await _revision_of(graph, entry, "edited on y"))["hash"]

        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="run-1", limit=5, lease_for=timedelta(minutes=10),
            now=datetime.now(UTC) + timedelta(hours=2),
        )

        assert await _conflict_tasks(graph, status="obsolete") == [], "not closed as «the other entry is gone»"
        items = [item for item in lease.items if item.request_fqn == task["fqn"]]
        assert len(items) == 1, lease
        item = items[0]
        rival_title = "the entry as main names it" if head else "the entry as y names it"
        assert (item.entry_fqn, item.other_entry_fqn, item.other_entry_hash, item.other_entry_title) == (
            entry, task["other"], rival_hash, rival_title,
        ), item
        assert item.current_hash == task["entry_hash"], "the entry is the text its line reads"


class TestTheQueueWeighsTheRivalText:
    @pytest.mark.parametrize("head", [False, True], ids=["a-branch-s-text", "the-head"])
    async def test_a_task_s_material_is_the_text_the_line_reads_and_the_rival_text(
        self, graph: Neo4jRepository, tmp_path: Path, head: bool,  # noqa: FBT001 — the parameter
    ) -> None:
        """What a run is handed weighs both texts: the line's and the rival's — not the line's text twice."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        rival = "r" * 3_000
        if head:
            await world.cut("y")
            await _edit(graph, entry, "y", "edited on y")
            await world.main_moves("c-main-edit")
            await _edit(graph, entry, "main", rival)
            await world.merge("y")
            await world.settle()
            read = "edited on y"
        else:
            await world.cut("y")
            await world.cut("z")
            await _edit(graph, entry, "z", "edited on z")
            await _edit(graph, entry, "y", rival)
            await world.merge("y")
            await world.merge("z")
            await world.settle()
            read = "edited on z"
        await _pass(graph)
        task = (await _conflict_tasks(graph))[0]

        rows = await graph.query(
            LINE_DUE_CYPHER, pid=PID, line=task["line_fqn"], now=(datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            scan=50, requested_only=False, uid="", retired=[], **await _line_due_params(graph, PID, task["line_fqn"]),
        )

        weights = {str(row["fqn"]): int(row["chars"]) for row in rows}
        assert weights.get(task["fqn"]) == len(read) + len(rival), weights
