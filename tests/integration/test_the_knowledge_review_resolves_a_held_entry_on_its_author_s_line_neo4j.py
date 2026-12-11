"""The knowledge review resolves a held entry on its author's line, on a real Neo4j (HK-D25, HK-7.43 part 4d-2b-2).

A held entry (`graph_service.domain.held`) keeps the branches its writer's working trees reported on
(`held_author_lines`). HK-D25 resolves it by the review, in order: the default line first (part 4d-2a); an entry that
does not hold there is asked on each of its author's lines; holding on one of them places it on that line and lifts
the hold; holding on none keeps it held, saying it holds on no line.

Every step travels the producer's road: the hold is the real layer's stamp (`EntryLayer.stamp`), the requests are
raised by the sweep and by the author-line step the sweep's RPC runs after it (`claim_author_lines`), leased by
`lease_claim_reviews`, recorded by `record_claim_review_outcomes`, applied by `apply_answered_reviews`.

WHAT TURNS THESE RED: an author's line asked before the default line answered, or never; a line the author did not
report on asked; a line whose code is older than the entry asked; the applier refusing the entry on a line where it
is not anchored; a verdict that holds not placing the entry on that line, or not lifting the hold; a verdict that does
not hold lifting it, or not saying it holds on no line; the same line asked twice.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_application import apply_answered_reviews, capture_code_checks
from graph_service.domain.claim_author_lines import raise_on_author_lines
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    Lease,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import REASON_OLD_BASE, Reading, SweepReport, sweep_claim_reviews
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.held import HELD_REASON, LINE_UNMEASURED, EntryLayer
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "79797979-7979-7979-7979-797979797979"
REPO = "68686868-6868-6868-6868-686868686868"
MAIN = f"{PID}::branch/{REPO}/main"
FEAT = f"{PID}::branch/{REPO}/feat/reconnect"
OTHER = f"{PID}::branch/{REPO}/feat/unrelated"
F = f"{PID}::python_function/m.f"
LINE_COMMITTED = "2026-12-01T12:00:00Z"
WRITTEN = "2026-11-30T00:00:00Z"
QUIET = timedelta(minutes=10)
T0 = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
WRITER_REASON = "the writer's line was not established, and the entry names code"
NOT_MEASURED = "no hook and no bridge of this session reported a working tree"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-07")]


async def _line(repo: Neo4jRepository, name: str, *, committed: str = LINE_COMMITTED) -> None:
    """A line somebody works on: a reader asked on it (KR-20), so every pass serves it."""
    await upsert_branch(
        repo, project_id=PID, repo_id=REPO, name=name, tip_sha=f"c-{name}", tip_committed_at=committed,
    )
    await repo.query(
        "MATCH (b:Branch {project_id: $pid, name: $name}) SET b.reader_seen_at = $now",
        pid=PID, name=name, now=T0.isoformat(),
    )


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """The base line ``main``; ``m.py`` holds ``f``."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                tip_sha="c-main", tip_committed_at=LINE_COMMITTED,
            )
            await repo.upsert_node("File", f"{PID}::file/ai-council/m.py", {
                "project_id": PID, "path": "ai-council/m.py", "name": "m.py",
            })
            await repo.upsert_node("Function", F, {
                "project_id": PID, "name": "f", "file_path": "ai-council/m.py", "ast_fingerprint": "fp-1",
                "start_line": 1, "end_line": 5,
            })
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _held(repo: Neo4jRepository, author_lines: tuple[str, ...] = ("feat/reconnect",)) -> str:
    """A held entry parked on ``main``, as the writer rule holds one by the table (`EntryLayer.stamp`) — with the
    lines its author's working trees reported on — documenting ``f``."""
    fqn = f"{PID}::knowledge/note/held"
    layer = EntryLayer(held_reason=WRITER_REASON, line_unmeasured=NOT_MEASURED, held_author_lines=author_lines)
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": "title of held", "type": "note", "content_hash": "h1",
        "content": "held: `f` adds one", **layer.stamp(WRITTEN),
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c-main")])
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) "
        "SET k.updated_at = datetime($at) MERGE (k)-[:DOCUMENTS]->(f)",
        k=fqn, f=F, at=WRITTEN,
    )
    return fqn


async def _pass(repo: Neo4jRepository) -> SweepReport:
    """One pass as the sweep's RPC runs it: the sweep, then the author-line step over its report."""
    report = await sweep_claim_reviews(repo, project_id=PID, quiet_window=QUIET, reading=Reading({}))
    await raise_on_author_lines(repo, project_id=PID, quiet_window=QUIET, reading=Reading({}), report=report)
    return report


async def _requests(repo: Neo4jRepository, entry: str) -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, entry_fqn: $e}) RETURN properties(r) AS r ORDER BY r.raised_at",
        pid=PID, e=entry,
    )
    return [dict(row["r"]) for row in rows]


async def _lease(repo: Neo4jRepository, at: datetime) -> Lease:
    return await lease_claim_reviews(
        repo, project_id=PID, run_id=f"run-{at.isoformat()}", limit=10, lease_for=timedelta(minutes=30), now=at,
    )


async def _answer(repo: Neo4jRepository, lease: Lease, at: datetime, still_holds: str) -> None:
    """Every code task of ``lease`` answered, recorded and applied — the producer's road."""
    outcomes = [
        ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED,
            answer_json=json.dumps({
                "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
                "still_holds": still_holds, "divergence": "", "relation": "",
                "what": "" if still_holds == "yes" else f"f subtracts one on {lease.branch}",
                "grounds": [{"source": "code", "ref": "m.py", "quote": "adds one"}], "checked_symbols": ["f"],
                "form": KNOWLEDGE_REVIEW_TASK_CODE, "entry_fqn": item.entry_fqn, "other_entry_fqn": "",
            }, sort_keys=True),
            model="sonnet", answered_by=("claude-sonnet-5",), reviewed_hash="h1", other_reviewed_hash="",
            checked_sha=lease.checkout_sha, checked_committed_at=LINE_COMMITTED, passes=1,
            first_answered_by=("claude-sonnet-5",), prompt_identity="kr-1",
        )
        for item in lease.items
    ]
    await record_claim_review_outcomes(repo, project_id=PID, run_id=lease.run_id, now=at, outcomes=outcomes)
    await capture_code_checks(repo, project_id=PID, request_fqns=[o.request_fqn for o in outcomes])
    await apply_answered_reviews(repo, project_id=PID, now=at)


async def _base_says(repo: Neo4jRepository, entry: str, still_holds: str) -> None:
    """The default line asked first (part 4d-2a), and answered ``still_holds``."""
    await _pass(repo)
    lease = await _lease(repo, T0)
    assert [(item.entry_fqn, lease.line_fqn) for item in lease.items] == [(entry, MAIN)], lease
    await _answer(repo, lease, T0 + timedelta(minutes=5), still_holds)


async def _state(repo: Neo4jRepository, entry: str) -> dict[str, Any]:
    """The entry's hold, its mark, whether delivery serves it, and the branches it is anchored on."""
    rows = await repo.query(
        f"MATCH (k:KnowledgeEntry {{fqn: $k}}) "
        f"RETURN k.{HELD_REASON} AS held, k.{LINE_UNMEASURED} AS mark, "
        f"{delivery_visibility_filter('k')} AS delivered, "
        f"[(k)-[:ANCHORED_IN]->(b:Branch) | b.name] AS branches",
        k=entry, uid="",
    )
    [row] = rows
    return {**dict(row), "branches": sorted(row["branches"])}


async def _asked_on(repo: Neo4jRepository, entry: str, line: str) -> list[dict[str, Any]]:
    return [r for r in await _requests(repo, entry) if r["line_fqn"] == line]


class TestTheAuthorsLineIsAskedOnlyAfterTheDefaultLine:
    async def test_nothing_is_asked_on_it_while_the_default_line_has_not_answered(
        self, graph: Neo4jRepository,
    ) -> None:
        """Control, HK-D25's order: the default line first — a held entry may well hold there."""
        await _line(graph, "feat/reconnect")
        held = await _held(graph)
        await _pass(graph)
        assert await _asked_on(graph, held, FEAT) == []
        assert len(await _asked_on(graph, held, MAIN)) == 1

    async def test_the_default_line_s_no_raises_a_task_on_the_author_s_line(self, graph: Neo4jRepository) -> None:
        """THE gap: an entry that does not hold on the default line was never asked anywhere else."""
        await _line(graph, "feat/reconnect")
        held = await _held(graph)
        await _base_says(graph, held, "no")
        report = await _pass(graph)
        [request] = await _asked_on(graph, held, FEAT)
        assert request["reasons"] == [REASON_OLD_BASE]
        assert report.found.get(REASON_OLD_BASE) == 1, report.found
        lease = await _lease(graph, T0 + timedelta(hours=1))
        assert lease.line_fqn == FEAT
        assert [item.entry_fqn for item in lease.items] == [held]

    async def test_a_line_the_author_did_not_report_on_is_not_asked(self, graph: Neo4jRepository) -> None:
        await _line(graph, "feat/reconnect")
        await _line(graph, "feat/unrelated")
        held = await _held(graph)
        await _base_says(graph, held, "no")
        await _pass(graph)
        assert len(await _asked_on(graph, held, FEAT)) == 1
        assert await _asked_on(graph, held, OTHER) == []

    async def test_a_line_whose_code_is_older_than_the_entry_waits(self, graph: Neo4jRepository) -> None:
        """R-KR-01: the entry was written from a working tree, and older code may not hold its work yet."""
        await _line(graph, "feat/reconnect", committed="2026-11-29T00:00:00Z")
        held = await _held(graph)
        await _base_says(graph, held, "no")
        report = await _pass(graph)
        assert await _asked_on(graph, held, FEAT) == []
        assert report.old_base_waiting == 1

    async def test_a_line_already_asked_is_not_asked_again(self, graph: Neo4jRepository) -> None:
        await _line(graph, "feat/reconnect")
        held = await _held(graph)
        await _base_says(graph, held, "no")
        await _pass(graph)
        lease = await _lease(graph, T0 + timedelta(hours=1))
        await _answer(graph, lease, T0 + timedelta(hours=1, minutes=5), "no")
        report = await _pass(graph)
        # The same text on the same line is the same request: asked again, it would stand pending under its old address.
        assert REASON_OLD_BASE not in report.found, report.found
        [request] = await _asked_on(graph, held, FEAT)
        assert request["status"] == "answered"


class TestTheAuthorsLineResolvesTheHold:
    async def test_an_entry_that_holds_there_is_placed_on_it_and_released(self, graph: Neo4jRepository) -> None:
        await _line(graph, "feat/reconnect")
        held = await _held(graph)
        await _base_says(graph, held, "no")
        await _pass(graph)
        lease = await _lease(graph, T0 + timedelta(hours=1))
        await _answer(graph, lease, T0 + timedelta(hours=1, minutes=5), "yes")
        state = await _state(graph, held)
        assert state["held"] is None
        assert state["delivered"] is True
        assert state["branches"] == ["feat/reconnect"], "the line it holds on, and only that one"
        assert state["mark"] == NOT_MEASURED, "the writer's line was still not measured"
        [request] = await _asked_on(graph, held, FEAT)
        assert request["application"] == "applied"
        assert "feat/reconnect" in request["application_cause"]
        assert "released" in request["application_cause"]

    async def test_an_entry_that_holds_on_no_line_stays_held_saying_so(self, graph: Neo4jRepository) -> None:
        await _line(graph, "feat/reconnect")
        held = await _held(graph)
        await _base_says(graph, held, "no")
        await _pass(graph)
        lease = await _lease(graph, T0 + timedelta(hours=1))
        await _answer(graph, lease, T0 + timedelta(hours=1, minutes=5), "no")
        state = await _state(graph, held)
        assert state["delivered"] is False
        assert state["branches"] == ["main"], "an entry that holds nowhere stays where it was parked"
        assert "holds on no line" in state["held"]
        assert "feat/reconnect" in state["held"]
        assert "f subtracts one on feat/reconnect" in state["held"]
        [request] = await _asked_on(graph, held, FEAT)
        assert request["application"] == "applied"
        assert "stays held" in request["application_cause"]

    async def test_a_line_still_to_ask_is_named_until_it_is_asked(self, graph: Neo4jRepository) -> None:
        """Two lines of the author: the first «no» does not say «no line» while the other has not answered."""
        await _line(graph, "feat/reconnect")
        await _line(graph, "feat/unrelated")
        held = await _held(graph, ("feat/reconnect", "feat/unrelated"))
        await _base_says(graph, held, "no")
        await _pass(graph)
        first = await _lease(graph, T0 + timedelta(hours=1))
        await _answer(graph, first, T0 + timedelta(hours=1, minutes=5), "no")
        state = await _state(graph, held)
        assert "holds on no line" not in state["held"]
        other = "feat/unrelated" if first.branch == "feat/reconnect" else "feat/reconnect"
        assert f"still to be checked on {other}" in state["held"]
