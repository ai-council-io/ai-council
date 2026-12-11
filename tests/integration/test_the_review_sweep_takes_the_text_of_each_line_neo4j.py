"""The review sweep takes an entry's text on each line as that line reads it (ADR-233 BR-D5; BR-4.4d-2a).

With revisions an entry has a text per line. The sweep's two first detections (`claim_reviews.sweep_claim_reviews`):

- detection 0 writes a position on each of a line's own entries over the code it is written on — and an entry
  EDITED on a branch is that branch's own: the branch holds a text of it to review, and the position is written over
  that text's hash. An entry the branch deleted takes no position there;
- detection 1 compares each position with the code and the text its line holds now: the code task it raises on a
  branch asks about the branch's text — the hash its verdict is applied against — and an entry the branch deleted
  raises none there.

The texts are written by the product's edit (`update_knowledge` / `delete_knowledge` on the writer's line, with
) over a real git history swept and settled by
the sweep's own passes. Each case is on an input where the head answers differently. The controls are `main`'s,
where the head is the text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import complete_anchors_for_repo
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import REASON_CODE_CHANGED, sweep_claim_reviews
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, Provenance, apply_claim_delta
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
    _World,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

#: A function a verdict was checked on that no line holds any more.
_GONE = "python_function/the_module.the_function_that_left"


async def _seen_hash(graph: Neo4jRepository, entry: str, branch: str) -> str:
    read = await get_knowledge(graph, PID, entry, AUTHOR, line=visibility.ReaderLine(branch=branch, repo_id=REPO))
    assert "error" not in read, read
    return str(read["content_hash"])


async def _edit_on(graph: Neo4jRepository, world: _World, entry: str, branch: str, content: str) -> None:
    edited = await update_knowledge(
        graph, PID, entry, title=f"the entry on {branch}", content=content, author_ids=[AUTHOR],
        expected_content_hash=await _seen_hash(graph, entry, branch),
        writer=visibility.WriterLine(branch=branch, repo_id=REPO),
    )
    assert isinstance(edited, dict) and edited.get("revision"), edited
    await world.settle()


async def _lines_are_worked_on(graph: Neo4jRepository) -> None:
    """What analysis and a reader leave on a line the sweep serves: its code is known (``main`` is the base, a
    branch has its overlay on its tip) and somebody read there lately (KR-20)."""
    await graph.query(
        "MATCH (b:Branch {project_id: $pid}) "
        "SET b.reader_seen_at = $now, "
        "    b.is_base = CASE WHEN b.name = 'main' THEN 'true' ELSE b.is_base END, "
        "    b.overlay_computed_at = CASE WHEN b.name = 'main' THEN b.overlay_computed_at ELSE $now END, "
        "    b.overlay_sha = CASE WHEN b.name = 'main' THEN b.overlay_sha ELSE b.tip_sha END",
        pid=PID, now=datetime.now(UTC).isoformat(),
    )


async def _sweep(graph: Neo4jRepository) -> None:
    """The branch sweep's completion of anchors on the tips it saw, then the review's pass."""
    await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
    await _lines_are_worked_on(graph)
    await sweep_claim_reviews(
        graph, project_id=PID, quiet_window=timedelta(0), code_quiet_window=timedelta(0),
        now=datetime.now(UTC) + timedelta(hours=1),
    )


async def _positions(graph: Neo4jRepository, entry: str) -> dict[str, str]:
    """The entry's live positions: line name → the hash of the text each was written over."""
    rows = await graph.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(b:Branch) "
        "WHERE coalesce(c.archived_at, '') = '' RETURN b.name AS line, c.entry_hash AS hash",
        fqn=entry,
    )
    return {str(r["line"]): str(r["hash"]) for r in rows}


async def _code_tasks(graph: Neo4jRepository, entry: str) -> dict[str, str]:
    """The standing code tasks about the entry: line name → the hash of the text each asks about."""
    rows = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, entry_fqn: $fqn}) "
        "WHERE $reason IN coalesce(r.reasons, []) AND r.status = 'pending' "
        "MATCH (b:Branch {fqn: r.line_fqn}) RETURN b.name AS line, r.entry_hash AS hash",
        pid=PID, fqn=entry, reason=REASON_CODE_CHANGED,
    )
    return {str(r["line"]): str(r["hash"]) for r in rows}


async def _verdict(graph: Neo4jRepository, entry: str, branch: str) -> None:
    """A reviewer's verdict on ``branch``, given about the text that line reads, over a function the line no longer
    holds — so the next pass finds its code moved."""
    outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, branch), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read=await _seen_hash(graph, entry, branch),
        content=ClaimContent(kind="code_description", check=CodeCheck(
            commit="c0", fingerprints={_GONE: "fingerprint-when-checked"},
        )),
        provenance=Provenance(review_run="run-1", model="model-x"),
    )])
    assert not outcome.refused, outcome


class TestDetectionZeroWritesAPositionOverTheLineSText:
    async def test_an_entry_edited_on_a_branch_is_that_branch_s_own(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")

        await _sweep(graph)

        positions = await _positions(graph, entry)
        assert positions.get("x") == await _seen_hash(graph, entry, "x"), positions
        assert positions.get("x") != await _hash(graph, entry), "the branch's position is over the head's text"

    async def test_main_s_position_stays_over_the_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control: the edit on ``x`` stays there."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")

        await _sweep(graph)

        assert (await _positions(graph, entry)).get("main") == await _hash(graph, entry)

    async def test_an_entry_the_branch_deleted_takes_no_position_there(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        receipt = await delete_knowledge(
            graph, PID, entry, AUTHOR, writer=visibility.WriterLine(branch="x", repo_id=REPO),
        )
        assert receipt.get("deleted") is True, receipt
        await world.settle()

        await _sweep(graph)

        positions = await _positions(graph, entry)
        assert "x" not in positions, positions
        assert positions.get("main") == await _hash(graph, entry), positions


class TestDetectionOneAsksAboutTheLineSText:
    async def test_a_code_task_on_the_branch_is_about_the_branch_s_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The task's hash is what its verdict is applied against (`claim_application`): with the head's, the
        verdict on ``x`` would be refused as stale every time."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        await _verdict(graph, entry, "x")

        await _sweep(graph)

        assert (await _code_tasks(graph, entry)).get("x") == await _seen_hash(graph, entry, "x")

    async def test_on_main_the_task_is_about_the_head(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """The control: the edit on ``x`` stays there."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _verdict(graph, entry, "main")
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")

        await _sweep(graph)

        assert (await _code_tasks(graph, entry)).get("main") == await _hash(graph, entry)

    async def test_no_task_about_an_entry_the_branch_deleted(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        await _verdict(graph, entry, "x")
        receipt = await delete_knowledge(
            graph, PID, entry, AUTHOR, writer=visibility.WriterLine(branch="x", repo_id=REPO),
        )
        assert receipt.get("deleted") is True, receipt
        await world.settle()

        await _sweep(graph)

        assert "x" not in await _code_tasks(graph, entry)
