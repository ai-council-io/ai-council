"""A reading of the writer's tree lands on the text its write produced, a revision included (ADR-233 BR-D1; BR-4.3b-2).

An edit from a line that is not the entry's own is recorded as a revision of that line (``line_edits``), and the
write answers with the revision's address (``revision``: ``<entry>@<n>``). The writer's hook then reports the tree
that edit was made over (``knowledge-tree``), naming the text the write produced — that address, not the entry. The
reading belongs to that text alone: it is what places the revision on its line (a clean tree — the observation whose
tip is the tree's HEAD; uncommitted work — the observation at which the landing pass finds it on the line), and the
entry's own reading, which describes the head's text, stays as it was.

Each case is on an input where a reading recorded only on entries answers differently:

- the reading is kept on the revision, and the head keeps the reading of its own text (on entries only, the address
  of a revision names nothing and nothing is recorded);
- a store by title that lands as a revision answers with its address, as the edit does (the second road builds its
  answer by hand, and a key it does not carry never reaches the hook);
- a revision written over a clean tree whose HEAD the line reaches later is placed at that observation, not at the
  observation of the write (with no reading on it, it is placed as a write without one);
- a revision written over uncommitted work waits for it, and the landing pass gives it its point when the work is on
  the line (a landing pass over entries only never looks at it, and it stays without a point);
- a revision's work overdue is not a review request: the reviewer's code task is about an entry.

The edits are the product's own — ``update_knowledge`` with the writer's line — over a real git history swept by
``sync_branches``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.write_scope import SeenFrom
from graph_service.domain.provenance import BASIS_CITED
from graph_service.domain.uncommitted import (
    STATE_LANDED,
    STATE_READ,
    TreeState,
    landed_work,
    record_written_over,
)

from tests.integration import test_the_branch_sweep_carries_a_revision_s_anchors_neo4j as sweep_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    _ORIGINAL,
    AUTHOR,
    PID,
    REPO,
    _commit,
    _content,
    _git,
)
from tests.integration.test_the_branch_sweep_carries_a_revision_s_anchors_neo4j import (
    _EDIT,
    _anchors,
    _edit,
    _Lines,
    _read_clean_tree,
    _world,
    _write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The sweep test's fixture: one Neo4j graph emptied around each case.
graph = sweep_world.graph

#: A file the entry cites and the line does not hold yet: the work a revision is written over.
_NEW_FILE = "svc/new_module.py"


async def _reading(graph: Neo4jRepository, text_fqn: str) -> dict[str, Any]:
    rows = await graph.query(
        "MATCH (t {fqn: $fqn}) WHERE t:KnowledgeEntry OR t:KnowledgeRevision "
        "RETURN t.uncommitted_state AS state, t.uncommitted_over AS over, t.uncommitted_files AS files",
        fqn=text_fqn,
    )
    row = dict(rows[0])
    row["files"] = json.loads(row["files"]) if row["files"] else None
    return row


async def _x_moves(world: _Lines, name: str) -> str:
    """Branch x takes a commit and the sweep observes it; the commit's sha."""
    _git(world.work, "checkout", "-q", "x")
    world.branches["x"] = _commit(world.work, name)
    _git(world.work, "checkout", "-q", "main")
    await world.sweep()
    return world.branches["x"]


async def _cites_a_new_file(graph: Neo4jRepository, entry: str) -> None:
    """The entry's author cited a file the line does not hold: what the entry is about (``ABOUT_COLUMNS``)."""
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.provenance_files = $cited, k.provenance_basis = $basis",
        fqn=entry, cited=json.dumps([_NEW_FILE]), basis=BASIS_CITED,
    )


async def _file_reaches_the_line(graph: Neo4jRepository) -> None:
    await graph.query(
        "CREATE (f:Entity:File {fqn: $fqn, project_id: $pid, path: $path, name: 'new_module.py'}) "
        "SET f.file_fingerprint = 'fp-landed'",
        fqn=f"{PID}::file/{REPO}/{_NEW_FILE}", pid=PID, path=f"{REPO}/{_NEW_FILE}",
    )


async def _over_uncommitted_work(graph: Neo4jRepository, text_fqn: str, head: str) -> None:
    assert await record_written_over(
        graph, project_id=PID, entry_fqn=text_fqn, repo_roots=(REPO,),
        tree=TreeState(state=STATE_READ, head=head, dirty=(_NEW_FILE,)),
    ), f"{text_fqn} names no text of this project"


async def _edited_on_x_over_a_new_file(graph: Neo4jRepository, tmp_path: Path) -> tuple[_Lines, str, str]:
    """An entry on main citing a file nobody committed yet, edited from x: the world, the entry, its revision."""
    world = await _world(tmp_path, graph)
    entry = await _write(graph, "the entry")
    await _cites_a_new_file(graph, entry)
    await world.cut("x")
    await world.settle()
    revision = str((await _edit(graph, entry, "x"))["revision"])
    await _over_uncommitted_work(graph, revision, world.branches["x"])
    return world, entry, revision


class TestTheReadingIsTheTexts:
    async def test_a_reading_after_an_edit_from_another_line_is_kept_on_its_revision(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        c0 = _git(world.work, "rev-parse", "main")
        await _read_clean_tree(graph, entry, c0)
        await world.cut("x")
        await world.settle()

        revision = str((await _edit(graph, entry, "x"))["revision"])
        assert revision.startswith(f"{entry}@"), revision
        recorded = await record_written_over(
            graph, project_id=PID, entry_fqn=revision, tree=TreeState(state=STATE_READ, head=world.branches["x"]),
        )

        assert recorded, "the address the write answered with names a text of this project"
        assert (await _reading(graph, revision))["over"] == world.branches["x"]
        assert (await _reading(graph, entry))["over"] == c0, "the head's reading describes the head's text"

    async def test_a_store_by_title_recorded_as_a_revision_answers_with_its_address(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()

        stored = await create_knowledge(
            graph, PID, "note", "the entry", "stored again on x", author_ids=[AUTHOR],
            anchors=[BranchAnchor(repo_id=REPO, branch="x", commit_sha="")],
            upsert_by_title=SeenFrom(visibility.WriterLine(branch="x", repo_id=REPO)),
        )

        assert isinstance(stored, dict) and stored.get("fqn") == entry, stored
        revision = str(stored.get("revision") or "")
        assert revision.startswith(f"{entry}@"), f"the store's answer names the revision it wrote: {stored}"
        assert await record_written_over(
            graph, project_id=PID, entry_fqn=revision, tree=TreeState(state=STATE_READ, head=world.branches["x"]),
        )

    async def test_another_project_s_revision_is_not_written(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()
        revision = str((await _edit(graph, entry, "x"))["revision"])

        assert not await record_written_over(
            graph, project_id="another-project", entry_fqn=revision, tree=TreeState(state=STATE_READ, head="abc"),
        )
        assert (await _reading(graph, revision))["state"] is None


class TestThePointOfARevision:
    async def test_a_revision_is_placed_at_the_commit_its_reading_names_not_at_the_write(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The edit is made in x's first observation over a tree whose HEAD x reaches only in its second."""
        world = await _world(tmp_path, graph)
        entry = await _write(graph, "the entry")
        await world.cut("x")
        await world.settle()

        revision = str((await _edit(graph, entry, "x"))["revision"])
        _git(world.work, "checkout", "-q", "x")
        x2 = _commit(world.work, "x2")
        _git(world.work, "checkout", "-q", "main")
        await record_written_over(graph, project_id=PID, entry_fqn=revision, tree=TreeState(state=STATE_READ, head=x2))
        await world.settle()
        assert [a["point"] for a in await _anchors(graph, revision)] == [None], (
            "x2 is not observed yet: the point waits for the observation that holds the work"
        )

        world.branches["x"] = x2
        await world.sweep()
        await world.settle()
        assert [a["point"] for a in await _anchors(graph, revision)] == [2], "x2 is x's second observation"
        assert await _content(graph, entry, "x") == _EDIT
        assert await _content(graph, entry, "main") == _ORIGINAL


class TestTheLanding:
    async def test_a_revision_over_uncommitted_work_waits_for_it_and_is_placed_when_it_lands(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, _entry, revision = await _edited_on_x_over_a_new_file(graph, tmp_path)
        assert (await _reading(graph, revision))["files"] == {_NEW_FILE: {"was": "", "work": None}}

        await world.settle()
        early = await landed_work(graph, project_id=PID, repo_roots=(REPO,))
        assert (early.looked, early.landed) == (1, 0), "the revision waits, and the landing pass looks at it"
        assert [a["point"] for a in await _anchors(graph, revision)] == [None], "its work is not on the line"

        tip = await _x_moves(world, "x2")
        await _file_reaches_the_line(graph)
        landing = await landed_work(graph, project_id=PID, repo_roots=(REPO,))

        assert landing.landed == 1
        assert (await _reading(graph, revision))["state"] == STATE_LANDED
        anchors = await _anchors(graph, revision)
        assert [a["point"] for a in anchors] == [2], f"the observation x is at when its work lands ({tip}): {anchors}"

    async def test_a_revision_s_work_overdue_is_not_asked_of_the_reviewer(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        _world_, _entry, revision = await _edited_on_x_over_a_new_file(graph, tmp_path)

        late = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=datetime.now(UTC) + timedelta(days=8))

        assert late.looked == 1, "the revision is looked at"
        assert late.overdue == (), f"the reviewer's code task is about an entry, not {revision}"
        assert [a["point"] for a in await _anchors(graph, revision)] == [None], "still waiting: no point"
