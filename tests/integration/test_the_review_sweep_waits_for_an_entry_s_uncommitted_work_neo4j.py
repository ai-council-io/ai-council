"""The review sweep waits for the work an entry was written over, and asks after seven days
(R-KR-54, R-KR-55, KC-2.22), against a real Neo4j.

An entry written while its writer's tree held the work uncommitted describes code its line does not
have yet. Measured against the line it reads as wrong, and the measurement is the work's absence,
not the entry's error. So until the work reaches the line, no detection checks the entry by code: no
position is taken for it on code without the work, and no code task is raised for it. When the line's
copy of every file it waits for moves, the mark is lifted in the same pass that checks it. When seven
days pass without that, the reviewer is asked once: does it hold at the line's code?

WHAT TURNS THESE RED: a baseline taken for a waiting entry; a code task raised for one; a landing
that leaves the entry unchecked in the pass that saw it; no request after seven days, a request before
them, or a second request for the same wait.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_reviews import (
    REASON_CODE_CHANGED,
    REASON_WORK_NOT_LANDED,
    SweepReport,
    sweep_claim_reviews,
)
from graph_service.domain.uncommitted import STATE_READ, TreeState, record_written_over
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "54545454-5454-5454-5454-545454545454"
REPO = "55555555-5555-5555-5555-555555555555"
MAIN = f"{PID}::branch/{REPO}/main"
ROOTS = ("ai-council",)
SCRIPT = "file/ai-council/setup.sh"
DEPLOY = "file/ai-council/deploy.sh"
NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-54")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True)
            await repo.query("MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c1'", b=MAIN)
            await _script(repo, "fp-1")
            await _script(repo, "fp-d1", identity=DEPLOY)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _script(repo: Neo4jRepository, fingerprint: str, *, identity: str = SCRIPT) -> None:
    """A script as the inventory writes it: a file no parser reads carries the same fingerprint as
    its review measure and as its line's copy."""
    path = identity.removeprefix("file/")
    await repo.upsert_node("File", f"{PID}::{identity}", {
        "project_id": PID, "path": path, "name": path.rsplit("/", 1)[-1],
        "content_fingerprint": fingerprint, "file_fingerprint": fingerprint,
    })


async def _entry(repo: Neo4jRepository, name: str, *, documents: tuple[str, ...] = (SCRIPT,)) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": name, "content_hash": f"h-{name}",
        "content": "The install script now syncs every workspace member.",
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c1")])
    for identity in documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (f:File {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            k=fqn, f=f"{PID}::{identity}",
        )
    return fqn


async def _written_over_the_script(repo: Neo4jRepository, entry: str, *, at: datetime = NOW) -> None:
    await record_written_over(
        repo, project_id=PID, entry_fqn=entry, repo_roots=ROOTS, now=at,
        tree=TreeState(state=STATE_READ, head="c1", root="/home/dev/checkout", dirty=("setup.sh",)),
    )


async def _sweep(repo: Neo4jRepository, *, at: datetime = NOW) -> SweepReport:
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=timedelta(0), repo_roots=ROOTS, now=at)


async def _positioned(repo: Neo4jRepository, entry: str) -> bool:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $e})-[:HAS_CLAIM]->(:KnowledgeClaim)-[:CLAIMED_ON]->(:Branch {fqn: $b}) "
        "RETURN count(*) AS n", e=entry, b=MAIN,
    )
    return int(rows[0]["n"]) > 0


async def _requests(repo: Neo4jRepository) -> list[tuple[str, tuple[str, ...]]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) RETURN r.entry_fqn AS entry, r.reasons AS reasons "
        "ORDER BY entry", pid=PID,
    )
    return [(str(r["entry"]).rsplit("/", 1)[-1], tuple(r["reasons"] or ())) for r in rows]


async def test_a_waiting_entry_takes_no_position_and_its_neighbour_does(graph: Neo4jRepository) -> None:
    waiting, control = await _entry(graph, "waiting"), await _entry(graph, "control")
    await _written_over_the_script(graph, waiting)

    await _sweep(graph)

    assert not await _positioned(graph, waiting), "measured on code without its work"
    assert await _positioned(graph, control)


async def test_a_waiting_entry_raises_no_code_task_when_the_line_moves(graph: Neo4jRepository) -> None:
    """Both entries hold positions on both scripts; then one is rewritten over uncommitted work on
    setup.sh, and the line changes deploy.sh. Only the entry that is not waiting is asked about."""
    waiting = await _entry(graph, "waiting", documents=(SCRIPT, DEPLOY))
    await _entry(graph, "control", documents=(SCRIPT, DEPLOY))
    await _sweep(graph)
    await _written_over_the_script(graph, waiting)
    await _script(graph, "fp-d2", identity=DEPLOY)

    report = await _sweep(graph, at=NOW + timedelta(minutes=5))

    assert await _requests(graph) == [("control", (REASON_CODE_CHANGED,))]
    assert report.work_landed == 0, "setup.sh did not move"


async def test_the_waited_for_file_moving_is_the_work_landing_and_its_change_is_asked_about(
    graph: Neo4jRepository,
) -> None:
    """The line's copy of the file it waits for moved: that IS the work reaching the line, by the only
    measure the line has. The mark is lifted, and the change is a code task like any other."""
    entry = await _entry(graph, "waiting")
    await _sweep(graph)
    await _written_over_the_script(graph, entry)
    await _script(graph, "fp-2")

    report = await _sweep(graph, at=NOW + timedelta(minutes=5))

    assert report.work_landed == 1
    assert await _requests(graph) == [("waiting", (REASON_CODE_CHANGED,))]


async def test_the_pass_that_sees_the_work_land_checks_the_entry(graph: Neo4jRepository) -> None:
    entry = await _entry(graph, "waiting")
    await _written_over_the_script(graph, entry)
    await _sweep(graph)
    assert not await _positioned(graph, entry)

    await _script(graph, "fp-with-the-work")
    report = await _sweep(graph, at=NOW + timedelta(hours=1))

    assert report.work_landed == 1
    assert await _positioned(graph, entry), "taken on the code that holds its work, in the same pass"
    assert await _requests(graph) == [], "landing is not a reason to ask"


async def test_after_seven_days_the_reviewer_is_asked_once(graph: Neo4jRepository) -> None:
    entry = await _entry(graph, "waiting")
    await _written_over_the_script(graph, entry)

    await _sweep(graph, at=NOW + timedelta(days=6))
    assert await _requests(graph) == []

    due = await _sweep(graph, at=NOW + timedelta(days=7, hours=1))
    assert await _requests(graph) == [("waiting", (REASON_WORK_NOT_LANDED,))]
    assert (due.raised, due.found.get(REASON_WORK_NOT_LANDED)) == (1, 1)

    again = await _sweep(graph, at=NOW + timedelta(days=8))
    assert (again.raised, again.already) == (0, 1), "the same wait is one request"
    assert len(await _requests(graph)) == 1

