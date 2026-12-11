"""Every code task the review sweep raises asks about the text its line reads (ADR-233 BR-D5; BR-4.4d-2b).

With revisions an entry has a text per line, and a code task's hash is the text its verdict is applied against
(`claim_application`): a task raised with the head's hash on a line that reads another text has its verdict refused
there as stale, every time. Detections 0 and 1 were moved to the line's text in BR-4.4d-2a; this file holds the
others that raise a code task:

- the old base (KC-3.1, R-KR-07) asks a base line about an entry no review has given a verdict there — after a
  branch's edit is merged, about the text the base line reads, and not at all about an entry a merged branch
  deleted;
- a borrowed position (detection 2) is asked about on the line that reads it — about that line's text, and not at
  all when that line reads the entry as deleted.

The texts are written by the product's edit (`update_knowledge` / `delete_knowledge` on the writer's line, with
) over a real git history swept and settled by
the branch sweep's own passes. Each case is on an input where the head answers differently; the controls are an
entry with no revision, where the head is the text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import complete_anchors_for_repo
from graph_service.domain.claim_reviews import REASON_BORROWED, REASON_OLD_BASE, Reading, sweep_claim_reviews
from graph_service.domain.knowledge.lifecycle import delete_knowledge

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _commit,
    _hash,
    _main_with_an_entry,
    _repo,
    _World,
    _write,
)
from tests.integration.test_the_review_sweep_takes_the_text_of_each_line_neo4j import (
    _edit_on,
    _seen_hash,
    _verdict,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

#: A pass that could read what agents were shown — nothing, so no request outweighs another (KR-9). The old base is
#: asked only by a pass holding a reading.
_NOBODY_READ = Reading(weights={}, window_days=14)


async def _sweep(graph: Neo4jRepository) -> None:
    """The branch sweep's completion of anchors, what analysis and a reader leave on a line the sweep serves (KR-20),
    then the review's pass. ``main`` is the base, its tip committed after every write; a branch has its overlay."""
    await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
    later = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
    await graph.query(
        "MATCH (b:Branch {project_id: $pid}) "
        "SET b.reader_seen_at = $now, "
        "    b.is_base = CASE WHEN b.name = 'main' THEN 'true' ELSE b.is_base END, "
        "    b.tip_committed_at = CASE WHEN b.name = 'main' THEN $later ELSE b.tip_committed_at END, "
        "    b.overlay_computed_at = CASE WHEN b.name = 'main' THEN b.overlay_computed_at ELSE $now END, "
        "    b.overlay_sha = CASE WHEN b.name = 'main' THEN b.overlay_sha ELSE b.tip_sha END",
        pid=PID, now=datetime.now(UTC).isoformat(), later=later,
    )
    await sweep_claim_reviews(
        graph, project_id=PID, quiet_window=timedelta(0), code_quiet_window=timedelta(0),
        now=datetime.now(UTC) + timedelta(hours=1), reading=_NOBODY_READ,
    )


async def _tasks(graph: Neo4jRepository, entry: str, reason: str) -> dict[str, str]:
    """The standing requests about the entry raised for ``reason``: line name → the hash of the text each asks
    about."""
    rows = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, entry_fqn: $fqn}) "
        "WHERE $reason IN coalesce(r.reasons, []) AND r.status = 'pending' "
        "MATCH (b:Branch {fqn: r.line_fqn}) RETURN b.name AS line, r.entry_hash AS hash",
        pid=PID, fqn=entry, reason=reason,
    )
    return {str(r["line"]): str(r["hash"]) for r in rows}


async def _delete_on(graph: Neo4jRepository, world: _World, entry: str, branch: str) -> None:
    receipt = await delete_knowledge(
        graph, PID, entry, AUTHOR, writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert receipt.get("deleted") is True, receipt
    await world.settle()


class TestTheOldBaseAsksAboutTheTextTheBaseLineReads:
    async def test_after_a_branch_s_edit_is_merged_the_task_is_about_that_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        await world.merge("x")
        await world.settle()
        main_reads = await _seen_hash(graph, entry, "main")
        assert main_reads != await _hash(graph, entry), "the input: main reads x's text after the merge"

        await _sweep(graph)

        assert (await _tasks(graph, entry, REASON_OLD_BASE)).get("main") == main_reads

    async def test_no_task_about_an_entry_a_merged_branch_deleted(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _delete_on(graph, world, entry, "x")
        await world.merge("x")
        await world.settle()

        await _sweep(graph)

        assert "main" not in await _tasks(graph, entry, REASON_OLD_BASE)

    async def test_an_entry_with_no_revision_is_asked_about_its_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control: the head is the text."""
        _world, entry = await _main_with_an_entry(tmp_path, graph)

        await _sweep(graph)

        assert (await _tasks(graph, entry, REASON_OLD_BASE)).get("main") == await _hash(graph, entry)


async def _borrowed_by_main(graph: Neo4jRepository, tmp_path: Path) -> tuple[_World, str]:
    """An entry written on ``x`` and checked there, merged into ``main``; then ``w``, cut from ``main``, checks it
    too. ``main`` holds no position of its own: both lines its text comes from hold one, so it borrows."""
    world = _World(graph, _repo(tmp_path))
    _commit(world.work, "c0")
    await world.sweep()
    await world.cut("x")
    entry = await _write(graph, "the entry", "what x wrote", branch="x")
    await world.settle()
    await _verdict(graph, entry, "x")
    await world.merge("x")
    await world.settle()
    await world.cut("w")
    return world, entry


class TestABorrowedPositionIsAskedAboutTheTextOfTheLineThatReadsIt:
    async def test_the_task_on_main_is_about_the_text_main_reads(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _borrowed_by_main(tmp_path=tmp_path, graph=graph)
        await _edit_on(graph, world, entry, "w", "what w says about it now")
        await _verdict(graph, entry, "w")
        await world.merge("w")
        await world.settle()
        main_reads = await _seen_hash(graph, entry, "main")
        assert main_reads != await _hash(graph, entry), "the input: main reads w's text after the merge"

        await _sweep(graph)

        assert (await _tasks(graph, entry, REASON_BORROWED)).get("main") == main_reads

    async def test_no_task_on_main_about_an_entry_main_reads_as_deleted(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _borrowed_by_main(tmp_path=tmp_path, graph=graph)
        await _verdict(graph, entry, "w")
        await _delete_on(graph, world, entry, "w")
        await world.merge("w")
        await world.settle()

        await _sweep(graph)

        assert "main" not in await _tasks(graph, entry, REASON_BORROWED)

    async def test_an_entry_with_no_revision_is_asked_about_its_head(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The control: the head is the text."""
        world, entry = await _borrowed_by_main(tmp_path=tmp_path, graph=graph)
        await _verdict(graph, entry, "w")
        await world.merge("w")
        await world.settle()

        await _sweep(graph)

        assert (await _tasks(graph, entry, REASON_BORROWED)).get("main") == await _hash(graph, entry)
