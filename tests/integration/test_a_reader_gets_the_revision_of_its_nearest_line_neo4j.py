"""A reader gets the text of an entry its line sees: the nearest line's, then the latest (ADR-233, BR-D5; BR-4.2).

The fragment under test is ``graph_service.domain.knowledge.revision_select`` — ``text_seen`` (which entries a
reader sees through any of their texts) and ``SELECTED_TEXT`` (which text it gets). It is spliced here into the
smallest reader there is; the product's readers take it in BR-4.4. The branch graph, forks, merges and points
are the product's own — a real git history swept by ``sync_branches`` and settled by the sweep's two passes.

What BR-4.3 will write and does not exist yet is planted, and said so where it is: the head's text after an edit
on its own line (with its anchor placed at the observation the edit was made in, and its ``based_on``).
Revisions are written by the one writer, ``revisions.write_revision``.

Each case is on an input where a wrong choice answers differently:

- scenario 2: a branch cut before an edit on ``main`` reads the text of its fork; ``main`` reads the edit — and
  without the revision half of ``text_seen`` the branch would not see the entry at all;
- scenario 3: an edit on a branch stays on the branch;
- the nearest line wins over a later observation on a farther one;
- a line merged later wins over the head on the target, without a conflict when it was edited from it;
- scenario 4: two branches edit one entry and both are merged — the later-merged text and the other's address;
  an edit from both resolves it;
- a branch's deletion hides the entry on that branch only; a wide reader gets the head.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ListLineCutoffsRequest,
    ListLineCutoffsResponse,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
)
from ai_council_shared.branch_vocabulary import BRANCH_ALL, TIP_MOVE_FORWARD
from graph_service.branch_sync_rpcs import BranchSyncRpcs
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchor_points import settle_anchor_points
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.queries import DELIVERY_CUT, KNOWLEDGE_FOR_ENTITIES_CYPHER
from graph_service.domain.knowledge.reads import _with_branch_scope  # noqa: PLC2701 — the splice today's readers use
from graph_service.domain.knowledge.revision_select import _HEAD_TEXT, SELECTED_TEXT, text_seen  # noqa: PLC2701
from graph_service.domain.knowledge.revisions import (
    HeadText,
    LineText,
    RevisionAnchor,
    write_revision,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.anchor_placement import Clone
from orchestrator_service.line_cutoffs import settle_line_cutoffs

from tests.neo4j_work import WorkCountingRepository

if TYPE_CHECKING:
    from pathlib import Path

    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "77777777-4242-4242-4242-777777777777"
REPO = "88888888-4242-4242-4242-888888888888"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000042"
_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}
_ORIGINAL = "the original text"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_text(name, encoding="utf-8")
    _git(work, "add", name)
    _git(work, "commit", "-m", name)
    return _git(work, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    return work


def _branch(name: str, tip: str) -> BranchSpec:
    return BranchSpec(name=name, tip_sha=tip, parent="main", parent_inferred=False, tip_move=TIP_MOVE_FORWARD)


class _Stub:
    """The graph-service stub as the sweep calls it, answered by the real servicer over the real graph."""

    def __init__(self, graph: Neo4jRepository) -> None:
        self._rpcs = BranchSyncRpcs()
        self._rpcs._repo = graph  # noqa: SLF001 — the mixin's one dependency

    async def list_line_cutoffs(self, request: ListLineCutoffsRequest) -> ListLineCutoffsResponse:
        return await self._rpcs.list_line_cutoffs(request)

    async def record_line_cutoffs(self, request: RecordLineCutoffsRequest) -> RecordLineCutoffsResponse:
        return await self._rpcs.record_line_cutoffs(request)


class _World:
    """One repository, its git history and the graph the sweep builds from it."""

    def __init__(self, graph: Neo4jRepository, work: Path) -> None:
        self.graph = graph
        self.work = work
        self.branches: dict[str, str] = {}
        self.merges: list[MergeSpec] = []

    async def sweep(self) -> None:
        main = _git(self.work, "rev-parse", "main")
        await sync_branches(
            self.graph, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=TIP_MOVE_FORWARD),
                *(_branch(name, tip) for name, tip in self.branches.items()),
            ],
            merges=list(self.merges),
        )

    async def settle(self) -> None:
        """The sweep's two passes: points for anchors whose reading can no longer arrive, forks and merges."""
        await settle_anchor_points(
            self.graph, project_id=PID, repo_id=REPO, now=datetime.now(UTC) + timedelta(hours=1),
        )
        result = BranchSyncResult()
        await settle_line_cutoffs(
            _Stub(self.graph), PID, RepoToSync(name="", repo_id=REPO), result,  # type: ignore[arg-type]
            Clone(self.work, shallow=False, beat=lambda _what: None),
        )
        assert result.errors == []

    async def main_moves(self, name: str) -> None:
        _git(self.work, "checkout", "-q", "main")
        _commit(self.work, name)
        await self.sweep()

    async def cut(self, name: str) -> None:
        _git(self.work, "checkout", "-q", "-b", name, "main")
        self.branches[name] = _commit(self.work, f"{name}1")
        _git(self.work, "checkout", "-q", "main")
        await self.sweep()

    async def merge(self, name: str) -> None:
        _git(self.work, "checkout", "-q", "main")
        _git(self.work, "merge", "-q", "--no-ff", "--no-edit", name)
        self.merges.append(MergeSpec(source=name, target="main"))
        await self.sweep()


async def _write(graph: Neo4jRepository, title: str, content: str, branch: str = "main") -> str:
    written = await create_knowledge(
        graph, PID, "note", title, content, author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="")],
    )
    assert isinstance(written, dict) and written.get("fqn"), written
    return str(written["fqn"])


def _sha(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


async def _hash(graph: Neo4jRepository, fqn: str) -> str:
    rows = await graph.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.content_hash AS h", fqn=fqn)
    return str(rows[0]["h"])


async def _anchor_as_written_on(world: _World, branch: str) -> RevisionAnchor:
    """The anchor the product gives a write on ``branch`` now — taken from a probe written there and settled."""
    probe = await _write(world.graph, f"probe on {branch} {datetime.now(UTC).isoformat()}", "probe", branch)
    await world.settle()
    rows = await world.graph.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->(b:Branch) RETURN b.fqn AS b, properties(a) AS a",
        fqn=probe,
    )
    assert len(rows) == 1 and rows[0]["a"].get("point_seq") is not None, rows
    return RevisionAnchor(branch_fqn=str(rows[0]["b"]), properties=dict(rows[0]["a"]))


async def _edit_on(world: _World, entry: str, branch: str, content: str, based_on: tuple[str, ...]) -> str:
    """A text written on ``branch``'s line — what BR-4.3 will record for an edit from that line."""
    anchor = await _anchor_as_written_on(world, branch)
    content_hash = _sha(content)
    written = await write_revision(
        world.graph, project_id=PID, entry_fqn=entry,
        source=LineText(
            anchors=(anchor,), based_on=based_on, title="t", content=content, fmt="markdown",
            content_hash=content_hash,
        ),
    )
    assert written is not None
    return written.fqn


async def _delete_on(world: _World, entry: str, branch: str, based_on: tuple[str, ...]) -> None:
    anchor = await _anchor_as_written_on(world, branch)
    written = await write_revision(
        world.graph, project_id=PID, entry_fqn=entry,
        source=LineText(anchors=(anchor,), based_on=based_on, tombstone=True),
    )
    assert written is not None


async def _edit_the_head(world: _World, entry: str, content: str, based_on: tuple[str, ...]) -> None:
    """An edit on the entry's own line: the head's text recorded (the real writer), then — PLANTED, as BR-4.3 will
    write it — the head takes the new text, its ``based_on``, and a point at the line's current observation."""
    before = await _hash(world.graph, entry)
    assert await write_revision(world.graph, project_id=PID, entry_fqn=entry, source=HeadText(before)) is not None
    await world.graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->(b:Branch) "
        "SET k.content = $content, k.content_hash = $hash, k.based_on = $based_on, "
        "a.point_seq = b.tip_seq, a.point_sha = b.tip_sha",
        fqn=entry, content=content, hash=_sha(content),
        based_on='["' + '","'.join(based_on) + '"]' if based_on else "[]",
    )


async def _edit_the_head_without_a_point(
    world: _World, entry: str, content: str, based_on: tuple[str, ...], tags: list[str],
) -> None:
    """An edit on the entry's own line as ``line_edits`` writes it (RM-7.14): the text before is kept whole — anchors,
    reading and all (``HEAD_REVISION_CYPHER``) — and the head's anchors are written anew with no point
    (``HEAD_ANCHORS_AFTER_AN_EDIT``), so the sweep places the head at the edit's observation."""
    before = await _hash(world.graph, entry)
    assert await write_revision(world.graph, project_id=PID, entry_fqn=entry, source=HeadText(before)) is not None
    await world.graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->(b:Branch) "
        "SET k.content = $content, k.content_hash = $hash, k.tags = $tags, k.based_on = $based_on, "
        "a.point_seq = null, a.point_sha = null, a.written_seq = coalesce(b.tip_seq, 0), a.written_at = $now, "
        "k.uncommitted_state = null, k.uncommitted_over = null, k.uncommitted_files = null, "
        "k.uncommitted_line = null",
        fqn=entry, content=content, hash=_sha(content), tags=tags,
        based_on='["' + '","'.join(based_on) + '"]' if based_on else "[]",
        now=datetime.now(UTC).isoformat(),
    )


async def _read_the_tree(world: _World, entry: str, state: str, files: str) -> None:
    """The reading of the writer's tree, as the hook's ``knowledge-tree`` call leaves it on the text it wrote over."""
    await world.graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.uncommitted_state = $state, "
        "k.uncommitted_over = $over, k.uncommitted_files = $files",
        fqn=entry, state=state, files=files, over=_git(world.work, "rev-parse", "main"),
    )


async def _scope(graph: Neo4jRepository, branch: str) -> visibility.ReadScope:
    return await visibility.read_scope(graph, project_id=PID, line=visibility.ReaderLine(branch=branch, repo_id=REPO))


async def _read(graph: Neo4jRepository, entry: str, branch: str, *, seen: str = "") -> dict[str, Any] | None:
    """What a reader on ``branch`` gets of ``entry``: the selected text, or None when it sees none."""
    scope = await _scope(graph, branch)
    rows = await graph.query(
        f"MATCH (k:KnowledgeEntry {{project_id: $pid, fqn: $fqn}}) WHERE {seen or text_seen(scope)} "
        f"WITH DISTINCT k WITH k, {SELECTED_TEXT} AS text RETURN text",
        pid=PID, fqn=entry, **scope.params(),
    )
    assert len(rows) <= 1, rows
    return dict(rows[0]["text"]) if rows and rows[0]["text"] is not None else None


async def _content(graph: Neo4jRepository, entry: str, branch: str) -> str | None:
    text = await _read(graph, entry, branch)
    assert text is None or not text["tombstone"], f"text_seen let a deletion through: {text}"
    return None if text is None else str(text["content"])


async def _main_with_an_entry(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str]:
    world = _World(graph, _repo(tmp_path))
    _commit(world.work, "c0")
    await world.sweep()
    entry = await _write(graph, "the entry", _ORIGINAL)
    await world.settle()
    return world, entry


class TestAnEditOnMainAfterTheFork:
    async def test_the_branch_reads_the_text_of_its_fork_and_main_the_edit(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Scenario 2: cut on Monday, the text corrected on main on Tuesday — the branch keeps Monday's."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await world.main_moves("c1")
        await _edit_the_head(world, entry, "corrected on main", (await _hash(graph, entry),))
        await world.settle()

        assert await _content(graph, entry, "main") == "corrected on main"
        assert await _content(graph, entry, "x") == _ORIGINAL
        text = await _read(graph, entry, "x")
        assert text is not None and text["revision"].startswith(f"{entry}@"), text
        assert text["conflict"] == "", "a text and the edit made from it on one line are not in conflict"

    async def test_the_head_s_own_predicate_alone_would_hide_the_entry_from_the_branch(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control for the case above: the head stands after the fork, only its revision is seen."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await world.main_moves("c1")
        await _edit_the_head(world, entry, "corrected on main", (await _hash(graph, entry),))
        await world.settle()

        scope = await _scope(graph, "x")
        assert scope.cutoffs, "the branch's view of main is cut at the fork"
        assert await _read(graph, entry, "x", seen=scope.predicate) is None


class TestAnEditOnABranch:
    async def test_stays_on_the_branch_until_it_is_merged(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """Scenario 3."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))

        assert await _content(graph, entry, "x") == "edited on x"
        assert await _content(graph, entry, "main") == _ORIGINAL
        assert await _content(graph, entry, "") == _ORIGINAL, "a reader naming no branch reads the default line"

        await world.merge("x")
        await world.settle()
        assert await _content(graph, entry, "main") == "edited on x", "merged later than the head was written"
        text = await _read(graph, entry, "main")
        assert text is not None and text["conflict"] == "", "x edited the head's text: no conflict"

    async def test_the_nearest_line_wins_over_a_later_observation_on_a_farther_one(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The branch's own text beats main's, though main's text stands on the larger number (and before the fork)."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        for step in range(4):
            await world.main_moves(f"m{step}")
        await _edit_the_head(world, entry, "corrected on main", (await _hash(graph, entry),))
        await world.cut("x")
        await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))
        await world.settle()

        rows = await graph.query(
            "MATCH (t:Entity)-[a:ANCHORED_IN]->(b:Branch) WHERE t.fqn = $fqn OR t.content = 'edited on x' "
            "RETURN b.name AS line, a.point_seq AS point",
            fqn=entry,
        )
        points = {str(row["line"]): int(row["point"]) for row in rows}
        assert points["x"] < points["main"], f"the input: x's point is the smaller number — {points}"
        assert await _content(graph, entry, "x") == "edited on x"
        assert await _content(graph, entry, "main") == "corrected on main"

    async def test_a_deletion_on_the_branch_hides_the_entry_there_only(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _delete_on(world, entry, "x", (await _hash(graph, entry),))

        assert await _read(graph, entry, "x") is None, "the deletion on x hides the entry there"
        chosen = await _read(graph, entry, "x", seen=(await _scope(graph, "x")).predicate)
        assert chosen is not None and chosen["tombstone"] is True, f"the choice is the deletion: {chosen}"
        assert await _content(graph, entry, "main") == _ORIGINAL


    async def test_two_texts_of_one_line_are_never_in_conflict_whatever_based_on_says(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """One line is one sequence of writes: its earlier text is history, not a rival — even with no ``based_on``."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.main_moves("c1")
        await _edit_the_head(world, entry, "rewritten on main", ())
        await world.settle()

        text = await _read(graph, entry, "main")
        assert text is not None and (text["content"], text["conflict"]) == ("rewritten on main", ""), text


class TestTwoBranchesEditOneEntry:
    async def test_the_later_merged_text_is_read_and_the_other_is_named(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Scenario 4: both edited the same text, both merged — the later merge, and the conflict named."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        original = await _hash(graph, entry)
        await world.cut("y")
        await world.cut("z")
        # z writes first and y later, y is merged first and z later: the order of merges decides, not of writes.
        await _edit_on(world, entry, "z", "edited on z", (original,))
        on_y = await _edit_on(world, entry, "y", "edited on y", (original,))
        await world.merge("y")
        await world.merge("z")
        await world.settle()

        text = await _read(graph, entry, "main")
        assert text is not None, text
        assert (text["content"], text["conflict"]) == ("edited on z", on_y), text

    async def test_an_edit_from_both_resolves_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        original = await _hash(graph, entry)
        await world.cut("y")
        await world.cut("z")
        await _edit_on(world, entry, "y", "edited on y", (original,))
        await _edit_on(world, entry, "z", "edited on z", (original,))
        await world.merge("y")
        await world.merge("z")
        await world.settle()
        hashes = await graph.query(
            "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
            "WHERE r.content IN ['edited on y', 'edited on z'] RETURN r.content_hash AS h",
            fqn=entry,
        )
        await world.main_moves("c-resolve")
        await _edit_the_head(world, entry, "both, reconciled", tuple(str(row["h"]) for row in hashes))
        await world.settle()

        text = await _read(graph, entry, "main")
        assert text is not None and (text["content"], text["conflict"]) == ("both, reconciled", ""), text


class TestAReaderWithoutANearestLine:
    async def test_a_wide_reader_gets_the_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))

        assert await _content(graph, entry, BRANCH_ALL) == _ORIGINAL

    async def test_an_entry_without_revisions_reads_its_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")

        text = await _read(graph, entry, "x")
        assert text == {
            "revision": "", "title": "the entry", "content": _ORIGINAL, "content_hash": await _hash(graph, entry),
            "format": "markdown", "tags": text["tags"] if text else None, "tombstone": False, "conflict": "",
        }, text


class TestARevisionWithoutAPoint:
    """RM-7.14: a text whose point the sweep has not placed yet must not hide a newer head on its own line.

    Measured on RM-7.6, 2026-12-10: the closing edit's revision stood at ``point_seq`` NULL — it waits for the work
    of the text it keeps to land (BR-D1) — while the edited head was placed at observation 6, and the closed entry
    read as in progress for every reader of the line. A revision without a point keeps the line's OLDER text, so it
    ranks below a placed text (``visibility.anchor_place``); the head, the newest text of its line (BR-D3), keeps the
    newest place when IT has no point yet."""

    async def test_a_copy_waiting_for_its_work_does_not_hide_the_closed_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        # A take and a close, with no sweep between them: the second copy is made from a head whose own point the
        # first edit cleared, and it keeps the reading of a text written over uncommitted work — as measured.
        await _edit_the_head_without_a_point(world, entry, "taken, in progress", (), ["status-in-progress"])
        await _read_the_tree(world, entry, "read", '{"src/work.py": {}}')
        await _edit_the_head_without_a_point(
            world, entry, "closed, the work is done", (await _hash(graph, entry),), ["status-done"],
        )
        await world.settle()

        waiting = await graph.query(
            "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(:KnowledgeEntry {fqn: $fqn}) "
            "MATCH (r)-[a:ANCHORED_IN]->(:Branch) WHERE r.content = 'taken, in progress' "
            "RETURN a.point_seq AS point, r.uncommitted_state AS reading, r.tags AS tags",
            fqn=entry,
        )
        assert [(row["point"], row["reading"], row["tags"]) for row in waiting] == [
            (None, "read", ["status-in-progress"]),
        ], f"the input is not the measured one — the copy waits for its work: {waiting}"

        text = await _read(graph, entry, "main")
        assert text is not None, text
        assert (text["content"], text["revision"], "status-done" in text["tags"]) == (
            "closed, the work is done", "", True,
        ), text

    async def test_a_revision_that_is_newer_than_the_head_is_still_read(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control: a text a later observation placed still wins over the head."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        revision = await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))
        await world.merge("x")
        await world.settle()

        text = await _read(graph, entry, "main")
        assert text is not None and (text["content"], text["revision"]) == ("edited on x", revision), text


class TestTheVectorIndexAsksWhichText:
    """BR-4.5: a reader of the vector index asks which text of each entry it gets — the address alone, never a body —
    and hands on only that text's point. Asked here on a real graph with a branch's revision, through the product's
    own statement (``reads._visible_texts_cypher``) and the product's no-line batch."""

    async def test_each_line_is_named_its_own_text_and_a_reader_without_a_line_the_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        from graph_service.domain.knowledge.reads import _visible_texts_cypher, visible_texts  # noqa: PLC2701

        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        revision = await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))

        async def _named(branch: str) -> list[dict[str, Any]]:
            scope = await _scope(graph, branch)
            rows = await graph.query(_visible_texts_cypher(scope), pid=PID, fqns=[entry], uid="", **scope.params())
            return [dict(row) for row in rows]

        assert await _named("x") == [{"fqn": entry, "revision": revision}], "x gets its own revision's point"
        assert await _named("main") == [{"fqn": entry, "revision": ""}], "main gets the head's point"
        batch = await visible_texts(graph, PID, [entry], line=visibility.NO_LINE)
        assert batch == {"entries": [{"fqn": entry, "revision": ""}]}, "no line: the default branch's view, the head"

    async def test_a_batch_asked_on_a_line_is_answered_on_it(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """BR-4.5b: the vector path's reader states its line, and the batch answers on it — the entry of a sibling
        branch is not named, the line's revision is, and the bodies are the line's text. A reader stating nothing is
        answered on the default branch, as the listing answers it (BR-4.5b-3): the sibling's entry is not named, the
        head is. Only the switch off reads every branch."""
        from graph_service.domain.knowledge.reads import get_knowledge_batch, visible_texts

        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await world.cut("y")
        sibling = await _write(graph, "written on y", "y's words", "y")
        await world.settle()
        revision = await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))
        on_x = visibility.ReaderLine(branch="x", repo_id=REPO)

        named = await visible_texts(graph, PID, [entry, sibling], line=on_x)
        assert named == {"entries": [{"fqn": entry, "revision": revision}]}, "y's entry or main's head reached x"
        bodies = await get_knowledge_batch(graph, PID, [entry, sibling], line=on_x)
        assert [(row["fqn"], row["content"]) for row in bodies["entries"]] == [(entry, "edited on x")]

        unscoped = await visible_texts(graph, PID, [entry, sibling], line=None)
        assert sorted(row["fqn"] for row in unscoped["entries"]) == sorted([entry, sibling]), "the switch is off"
        stated_nothing = await visible_texts(graph, PID, [entry, sibling], line=visibility.NO_LINE)
        assert stated_nothing == {"entries": [{"fqn": entry, "revision": ""}]}, "y's entry reached a lineless reader"
        bodies_of_nothing = await get_knowledge_batch(graph, PID, [entry, sibling], line=visibility.NO_LINE)
        assert [(row["fqn"], row["content"]) for row in bodies_of_nothing["entries"]] == [(entry, _ORIGINAL)], (
            "a reader with no line got a branch's entry or a branch's text"
        )
        asked_for_all = await visible_texts(graph, PID, [entry, sibling], line=visibility.ReaderLine(branch="*"))
        assert sorted(row["fqn"] for row in asked_for_all["entries"]) == sorted([entry, sibling]), (
            "every branch, asked for by name (dev_bench), lost one"
        )

    async def test_a_line_that_deleted_the_entry_is_named_nothing(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control on the other side: a deletion on x hides the entry from x — no point of it reaches x."""
        from graph_service.domain.knowledge.reads import _visible_texts_cypher  # noqa: PLC2701

        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _delete_on(world, entry, "x", (await _hash(graph, entry),))

        scope = await _scope(graph, "x")
        rows = await graph.query(_visible_texts_cypher(scope), pid=PID, fqns=[entry], uid="", **scope.params())
        assert rows == []


class TestTheReconcileReadsEveryText:
    """BR-4.5b-3b: the hourly vector reconcile (KR-55) judges every TEXT a reader may be handed — each entry's head and
    each revision holding a text — so a revision no write road gave a point (the head's text kept by an edit on its
    own line, a restore) gets one, and a stale one is rebuilt with its own body. Asked through the product's narrow
    reads on a real graph of a real git history."""

    async def test_every_revision_holding_a_text_is_listed_and_read_by_its_address(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        from graph_service.domain.knowledge import listing  # noqa: PLC0415
        from graph_service.domain.knowledge.lifecycle import delete_knowledge  # noqa: PLC0415

        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        on_x = await _edit_on(world, entry, "x", "edited on x", (await _hash(graph, entry),))
        await world.main_moves("c1")
        await _edit_the_head(world, entry, "corrected on main", (await _hash(graph, entry),))
        kept = await graph.query(
            "MATCH (r:KnowledgeRevision {entry_fqn: $fqn}) WHERE r.fqn <> $on_x RETURN r.fqn AS fqn",
            fqn=entry, on_x=on_x,
        )
        assert len(kept) == 1, kept
        head_kept = str(kept[0]["fqn"])
        await world.cut("y")
        await _delete_on(world, entry, "y", (_sha("corrected on main"),))
        gone = await _write(graph, "deleted for everyone", "gone")
        await world.settle()
        gone_on_x = await _edit_on(world, gone, "x", "gone, edited on x", (await _hash(graph, gone),))
        assert (await delete_knowledge(graph, PID, gone, caller_user_id=AUTHOR)).get("deleted"), "the real delete"

        asked = listing.ListingAsk(
            project_id=PID, line=visibility.ReaderLine(branch=BRANCH_ALL), apply_branch_scope=True,
        )
        listed = await listing.list_revision_titles(graph, asked)

        stored = {
            str(row["fqn"]): (str(row["title"]), str(row["h"]))
            for row in await graph.query(
                "MATCH (r:KnowledgeRevision) RETURN r.fqn AS fqn, r.title AS title, r.content_hash AS h",
            )
        }
        assert sorted(listed["revisions"], key=lambda row: row["revision"]) == sorted([
            {"revision": on_x, "fqn": entry, "title": stored[on_x][0], "type": "note",
             "content_hash": _sha("edited on x")},
            {"revision": head_kept, "fqn": entry, "title": "the entry", "type": "note",
             "content_hash": stored[head_kept][1]},
        ], key=lambda row: row["revision"]), (
            "a revision holding a text was left out, or a deletion on a line, or a revision of an entry deleted for "
            f"everyone (ADR-191 removes its points by the entry's fqn) was listed: {listed}"
        )
        assert stored[head_kept][1], "the kept text has no hash"
        assert stored[head_kept][1] != _sha("corrected on main"), "the kept text is the edit, not the old one"

        tombstone = await graph.query(
            "MATCH (r:KnowledgeRevision {entry_fqn: $fqn, tombstone: 'true'}) RETURN r.fqn AS fqn", fqn=entry,
        )
        assert len(tombstone) == 1, tombstone
        bodies = await listing.revision_bodies(
            graph, PID, [on_x, head_kept, str(tombstone[0]["fqn"]), f"{entry}@99", f"{gone_on_x}"],
        )
        assert bodies["revisions"].pop(gone_on_x) == "gone, edited on x", "a body is read by its address alone"
        assert bodies == {"revisions": {on_x: "edited on x", head_kept: _ORIGINAL}}, (
            "a deletion on a line or an address that is no revision was answered, or a listed one was missed"
        )
        assert await listing.revision_bodies(graph, "another-project", [on_x]) == {"revisions": {}}

    async def test_a_read_by_address_for_every_branch_is_the_head_s_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The head's point holds the head's text: the reconcile reads the head's body for every branch. A read with
        no line is the default branch's view, which hands over a text the default line wrote over an entry merged
        from a branch — the head's point would then hold a revision's words under the head's key."""
        from graph_service.domain.knowledge.reads import get_knowledge  # noqa: PLC0415

        world = _World(graph, _repo(tmp_path))
        _commit(world.work, "c0")
        await world.sweep()
        await world.cut("x")
        entry = await _write(graph, "written on x", _ORIGINAL, "x")
        await world.settle()
        await world.merge("x")
        await world.settle()
        # A later observation of main: at the merge's own one the head is taken as the newer text (revision_select).
        await world.main_moves("c1")
        await _edit_on(world, entry, "main", "edited on main", (await _hash(graph, entry),))

        lineless = await get_knowledge(graph, PID, entry, line=visibility.NO_LINE)
        assert lineless["content"] == "edited on main", f"the hazard this guards is not on this input: {lineless}"
        every_branch = await get_knowledge(graph, PID, entry, line=visibility.ReaderLine(branch=BRANCH_ALL))
        assert (every_branch["content"], every_branch.get("revision", "")) == (_ORIGINAL, "")


# --- BR-D8: the hook's delivery query, as today and with the choice spliced ---------------------------------------

_FILE = f"{PID}::file/src/app.py"
_ENTRIES_ON_THE_FILE = 60
#: The threshold of BR-D8: at most +10 % store accesses on the hook's delivery query.
_CEILING = 1.10


def _delivery_as_today(scope: visibility.ReadScope) -> str:
    """The product's delivery read with the head's text in place of the choice, under the head's own predicate: what
    the choice costs is measured against it (since BR-4.4a the product's read chooses)."""
    query = KNOWLEDGE_FOR_ENTITIES_CYPHER.replace(SELECTED_TEXT, _HEAD_TEXT)
    if not scope.filtered:
        return query
    head, cut, tail = query.partition(DELIVERY_CUT)
    return f"{head} AND {scope.predicate}{cut}{tail}"


def _delivery_choosing(scope: visibility.ReadScope) -> str:
    """The product's delivery read: seen through any text, cut to the reader's limit, then each entry's text chosen
    once (the shape ``revision_select`` prescribes)."""
    return _with_branch_scope(KNOWLEDGE_FOR_ENTITIES_CYPHER, scope)


async def _documented_file(world: _World, revised: int) -> list[str]:
    """``_ENTRIES_ON_THE_FILE`` entries on main documenting one file; ``x`` cut; ``revised`` of them edited after the
    fork — half on main (the head moves past the fork), half on x."""
    _commit(world.work, "c0")
    await world.sweep()
    async with world.graph.write_transaction("File") as tx:
        await tx.query("CREATE (f:Entity:File {fqn: $fqn, project_id: $pid, path: 'src/app.py'})", fqn=_FILE, pid=PID)
    entries = [await _write(world.graph, f"entry {i}", f"body {i}") for i in range(_ENTRIES_ON_THE_FILE)]
    await world.graph.query(
        "MATCH (f:File {fqn: $file}) UNWIND $entries AS fqn MATCH (k:KnowledgeEntry {fqn: fqn}) "
        "MERGE (k)-[:DOCUMENTS {patterns: '[\"src/app.py\"]'}]->(f)",
        file=_FILE, entries=entries,
    )
    await world.settle()
    await world.cut("x")
    await world.main_moves("c1")
    for i, entry in enumerate(entries[:revised]):
        if i % 2:
            await _edit_on(world, entry, "x", f"body {i} edited on x", (await _hash(world.graph, entry),))
        else:
            await _edit_the_head(world, entry, f"body {i} corrected on main", (await _hash(world.graph, entry),))
    await world.settle()
    return entries


async def _cost(repo: WorkCountingRepository, branch: str) -> tuple[int, int, int, int]:
    """Store accesses and rows of the delivery query as today, then with the choice: (today, choosing, rows, rows)."""
    scope = await _scope(repo, branch)
    params = {"fqns": [_FILE], "pid": PID, "uid": AUTHOR, **scope.params()}
    async with repo.counting(PID) as today:
        before = await repo.query(_delivery_as_today(scope), **params)
    async with repo.counting(PID) as choosing:
        after = await repo.query(_delivery_choosing(scope), **params)
    return today.db_hits, choosing.db_hits, len(before), len(after)


@pytest_asyncio.fixture
async def counted(
    neo4j_container: Neo4jContainer, graph: Neo4jRepository,
) -> AsyncGenerator[WorkCountingRepository, None]:
    repo = WorkCountingRepository(
        AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password")),
    )
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        try:
            yield repo
        finally:
            await repo.close()


class TestTheHotPathPaysForTheChoice:
    """BR-D8: the hook's delivery query costs at most +10 % with the choice spliced — measured, not timed."""

    @pytest.mark.parametrize("revised", [0, _ENTRIES_ON_THE_FILE // 10], ids=["no-revisions", "a-tenth-revised"])
    @pytest.mark.parametrize("branch", ["main", "x"])
    async def test_within_the_ceiling(
        self, graph: Neo4jRepository, counted: WorkCountingRepository, tmp_path: Path, revised: int, branch: str,
    ) -> None:
        world = _World(graph, _repo(tmp_path))
        await _documented_file(world, revised)
        today, choosing, rows_today, rows_choosing = await _cost(counted, branch)

        print(f"BR-D8 {branch} revised={revised}: {today} -> {choosing} db hits ({choosing / today - 1:+.2%}), "
              f"rows {rows_today} -> {rows_choosing}")
        assert rows_choosing >= rows_today, "the choice hides nothing the head showed"
        assert choosing <= today * _CEILING, f"{today} -> {choosing} db hits, past +10 %"
