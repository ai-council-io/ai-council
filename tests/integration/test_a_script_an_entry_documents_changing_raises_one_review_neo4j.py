"""An entry about a file no parser reads — a script, a compose file, a config — gets a code task when
that file changes on its line (R-KR-56, KC-2.24), against a real Neo4j.

The sweep asks about an entry when the code it was checked on moved: the fingerprints of the
functions and classes it refers to (ADR-195, KC-2.20). A script has no functions, so an entry about
`setup.sh` was never asked about, whatever happened to the script. Such a file now carries
`content_fingerprint` (written by the inventory, `_build_file_properties`), read where a symbol's
fingerprint would be — and the code task then hands the reviewer the diff of that file, whole.

WHAT TURNS THESE RED: the file's fingerprint not read for a file the entry documents; the position of
an entry written before the file was measured never given the file; the task's symbol for the file
carrying no path to diff; a branch's own copy of the script not read where the branch put it; a
change of another file asking about the entry.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import set_branch_parent, set_overlay_watermark, upsert_branch
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import (
    REASON_BORROWED,
    REASON_CODE_CHANGED,
    SweepReport,
    sweep_claim_reviews,
)
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, apply_claim_delta, symbols_on_line
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "56565656-5656-5656-5656-565656565656"
REPO = "57575757-5757-5757-5757-575757575757"
MAIN = f"{PID}::branch/{REPO}/main"
FEAT = f"{PID}::branch/{REPO}/feat"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat"))
SCRIPT, OTHER = "file/ai-council/setup.sh", "file/ai-council/deploy.sh"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-56")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
            )
            await repo.query("MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c1'", b=MAIN)
            await _file(repo, SCRIPT, "fp-install-1")
            await _file(repo, OTHER, "fp-deploy-1")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _file(repo: Neo4jRepository, identity: str, fingerprint: str | None, *, layer: str = PID) -> None:
    """A file as the inventory writes it: its path, and the fingerprint of its content (None — a file
    written before the inventory measured it)."""
    path = identity.removeprefix("file/")
    await repo.upsert_node("File", f"{layer}::{identity}", {
        "project_id": layer, "path": path, "name": path.rsplit("/", 1)[-1],
        **({"content_fingerprint": fingerprint} if fingerprint else {}),
    })
    if fingerprint is None:
        await repo.query("MATCH (f:File {fqn: $f}) REMOVE f.content_fingerprint", f=f"{layer}::{identity}")


async def _entry(repo: Neo4jRepository, name: str, *, documents: str = SCRIPT, branch: str = "main") -> str:
    """An entry written on ``branch`` about one file — the text names no code, the anchor is the file."""
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": name, "content_hash": "h1",
        "content": "Install with the script; it syncs every workspace member.",
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="c1")])
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}), (f:File {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
        k=fqn, f=f"{PID}::{documents}",
    )
    return fqn


async def _sweep(repo: Neo4jRepository) -> SweepReport:
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=timedelta(0))


async def _position(repo: Neo4jRepository, entry: str, line: str = MAIN) -> dict[str, Any] | None:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $e})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(:Branch {fqn: $b}) "
        "RETURN properties(c) AS c", e=entry, b=line,
    )
    return dict(rows[0]["c"]) if rows else None


async def _pending(repo: Neo4jRepository) -> list[tuple[str, str]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, status: 'pending'}) "
        "RETURN r.task AS task, r.entry_fqn AS entry ORDER BY entry", pid=PID,
    )
    return [(str(r["task"]), str(r["entry"]).rsplit("/", 1)[-1]) for r in rows]


async def _feat_worked_on(repo: Neo4jRepository) -> None:
    """``feat`` as a line somebody works on: a commit on record (KR-16), and moved off the tip it was born
    at — cut at ``cut`` and committed to since, now at ``s1``. A line still at its first recorded tip is a
    snapshot nobody works on (KR-19)."""
    for tip in ("cut", "s1"):
        await upsert_branch(repo, project_id=PID, repo_id=REPO, name="feat", tip_sha=tip)


class TestAnEntryAboutAScript:
    async def test_its_position_holds_the_content_of_the_script_and_raises_nothing(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "install")

        report = await _sweep(graph)

        position = await _position(graph, entry)
        assert position is not None
        assert position["verified_fingerprints"] == f'{{"{SCRIPT}": "fp-install-1"}}'
        assert (report.baselined, report.raised) == (1, 0), "a save is no reason (R-KR-01)"

    async def test_the_script_changing_raises_one_code_task(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "install")
        await _sweep(graph)
        await _file(graph, SCRIPT, "fp-install-2")

        report = await _sweep(graph)

        assert report.found == {REASON_CODE_CHANGED: 1}
        assert await _pending(graph) == [("code", "install")]

    async def test_another_script_changing_raises_nothing(self, graph: Neo4jRepository) -> None:
        """Control: the change has to be of the file the entry documents."""
        await _entry(graph, "install")
        await _sweep(graph)
        await _file(graph, OTHER, "fp-deploy-2")

        report = await _sweep(graph)

        assert (report.found, await _pending(graph)) == ({}, [])

    async def test_the_task_names_the_script_to_diff_whole(self, graph: Neo4jRepository) -> None:
        """The reviewer's evidence is the diff of the symbol's file; a symbol with no place — a file
        is one — is diffed whole (`_evidence_files`)."""
        await _entry(graph, "install")
        await _sweep(graph)

        on_line = await symbols_on_line(
            graph, project_id=PID, repo_id=REPO, branch="main", identities=[SCRIPT],
        )

        symbol = on_line[SCRIPT]
        assert (symbol.kind, symbol.file_path, symbol.start_line) == ("File", "ai-council/setup.sh", None)
        assert symbol.fingerprint == "fp-install-1"


class TestAnEntryPositionedBeforeTheScriptWasMeasured:
    async def test_takes_the_script_once_it_is_measured_and_raises_nothing_for_it(
        self, graph: Neo4jRepository,
    ) -> None:
        """A position written before the inventory measured the file holds no file. Once the file
        carries a fingerprint, the next pass takes it into the position — measured from there, so
        that pass raises nothing — and its next change raises a task."""
        await _file(graph, SCRIPT, None)
        entry = await _entry(graph, "install")
        await _sweep(graph)
        before = await _position(graph, entry)
        assert before is not None and before["verified_fingerprints"] == "{}"

        await _file(graph, SCRIPT, "fp-install-1")
        report = await _sweep(graph)

        after = await _position(graph, entry)
        assert after is not None and after["verified_fingerprints"] == f'{{"{SCRIPT}": "fp-install-1"}}'
        assert (report.baselines_retaken, report.raised) == (1, 0)

        await _file(graph, SCRIPT, "fp-install-2")
        assert (await _sweep(graph)).found == {REASON_CODE_CHANGED: 1}

    async def test_a_position_that_holds_the_script_is_not_taken_again(self, graph: Neo4jRepository) -> None:
        """Control for the retake: it is for a file the position lacks, not every pass."""
        await _entry(graph, "install")
        await _sweep(graph)

        report = await _sweep(graph)

        assert (report.baselined, report.baselines_retaken) == (0, 0)


class TestABranchCopyOfTheScript:
    async def test_the_branch_reads_its_own_copy_and_its_change_raises_a_task_there(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat_worked_on(graph)
        # The order of a recompute: its nodes, then its watermark. A node written after the
        # watermark is an overlay being recomputed, and its fingerprint is not signed (KR-67).
        await _file(graph, SCRIPT, "fp-install-feat-1", layer=FEAT_OVERLAY)
        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha="s1")
        entry = await _entry(graph, "install", branch="feat")
        await _sweep(graph)
        position = await _position(graph, entry, FEAT)
        assert position is not None
        assert position["verified_fingerprints"] == f'{{"{SCRIPT}": "fp-install-feat-1"}}', (
            "the branch changed the script — its position is measured on the branch's copy"
        )

        await _file(graph, SCRIPT, "fp-install-feat-2", layer=FEAT_OVERLAY)
        report = await _sweep(graph)

        assert report.found == {REASON_CODE_CHANGED: 1}


class TestAReviewedEntryAboutAScriptABranchChanged:
    async def test_the_branch_that_changed_the_script_is_asked_about_it(self, graph: Neo4jRepository) -> None:
        """A position review checked on ``main`` is read by ``feat``; ``feat`` changed the script it
        was checked on — the entry is anchored to code the branch's overlay holds, so the branch asks
        (detection 2, `OVERLAY_ANCHORED_CYPHER`)."""
        await _feat_worked_on(graph)
        await set_branch_parent(graph, project_id=PID, repo_id=REPO, child="feat", parent="main")
        entry = await _entry(graph, "install")
        outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(
                kind="code_description", check=CodeCheck(commit="c1", fingerprints={SCRIPT: "fp-install-1"}),
            ),
        )])
        assert not outcome.refused, outcome.refused
        await _file(graph, SCRIPT, "fp-install-feat", layer=FEAT_OVERLAY)
        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha="s1")

        report = await _sweep(graph)

        assert report.found == {REASON_BORROWED: 1}
        rows = await graph.query(
            "MATCH (r:ClaimReviewRequest {status: 'pending'}) RETURN r.line_fqn AS line, r.reasons AS reasons",
        )
        assert [(str(r["line"]), list(r["reasons"])) for r in rows] == [(FEAT, [REASON_BORROWED])]
