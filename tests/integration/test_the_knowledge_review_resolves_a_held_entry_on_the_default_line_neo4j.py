"""The knowledge review resolves a held entry on the default line, on a real Neo4j (HK-D25, HK-7.43 part 4d-2a).

A held entry (`graph_service.domain.held`) was written from a session whose line nobody measured, tied to code, by a
person who codes elsewhere: nobody can tell on which line its claim is true, so it is saved and not delivered. HK-D25
gives its resolution to the system, not to a person: the knowledge review checks it against the code of the default
line, and an entry that holds there is released onto it; one that does not stays held, with the review's reason.

Every step travels the producer's road: the hold is the real layer's stamp (`EntryLayer.stamp`), the request is raised
by the sweep, leased by `lease_claim_reviews`, recorded by `record_claim_review_outcomes`, applied by
`apply_answered_reviews`; whether delivery serves the entry is asked of the real predicate
(`drafts.delivery_visibility_filter`).

WHAT TURNS THESE RED: the old base not raising a held entry, or raising it before the line stands on code as new as
the entry; the lease not handing it out; the applier refusing it as shown to nobody; a verdict that holds not releasing
it, or releasing the «not measured» mark with it; a verdict that does not hold releasing it, or keeping the writer's
reason instead of the review's; any other detection giving a held entry a position of its own.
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

PID = "78787878-7878-7878-7878-787878787878"
REPO = "67676767-6767-6767-6767-676767676767"
MAIN = f"{PID}::branch/{REPO}/main"
F = f"{PID}::python_function/m.f"
LINE_COMMITTED = "2026-12-01T12:00:00Z"
WRITTEN = "2026-11-30T00:00:00Z"
QUIET = timedelta(minutes=10)
T0 = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
WRITER_REASON = "the writer's line was not established, and the entry names code"
NOT_MEASURED = "no hook and no bridge of this session reported a working tree"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-07")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """The base line ``main`` at ``c-main``; ``m.py`` holds ``f``."""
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


async def _entry(repo: Neo4jRepository, name: str, *, held: bool, written: str = WRITTEN) -> str:
    """An entry parked on ``main`` as a new entry with no anchors of its own is — documenting ``f``; held as the
    writer rule holds one (`EntryLayer.stamp`) when ``held``."""
    fqn = f"{PID}::knowledge/note/{name}"
    layer = EntryLayer(held_reason=WRITER_REASON, line_unmeasured=NOT_MEASURED) if held else EntryLayer()
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": f"title of {name}", "type": "note", "content_hash": "h1",
        "content": f"{name}: `f` adds one", **layer.stamp(written),
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c-main")])
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) "
        "SET k.updated_at = datetime($at) MERGE (k)-[:DOCUMENTS]->(f)",
        k=fqn, f=F, at=written,
    )
    return fqn


async def _sweep(repo: Neo4jRepository) -> SweepReport:
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=QUIET, reading=Reading({}))


async def _requests(repo: Neo4jRepository, entry: str) -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, entry_fqn: $e}) RETURN properties(r) AS r ORDER BY r.raised_at",
        pid=PID, e=entry,
    )
    return [dict(row["r"]) for row in rows]


async def _lease(repo: Neo4jRepository, at: datetime) -> Lease:
    return await lease_claim_reviews(
        repo, project_id=PID, run_id="run-held", limit=10, lease_for=timedelta(minutes=30), now=at,
    )


async def _answer(repo: Neo4jRepository, lease: Lease, at: datetime, still_holds: str) -> None:
    """Every code task of ``lease`` answered, recorded and applied — the producer's road."""
    outcomes = [
        ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED,
            answer_json=json.dumps({
                "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
                "still_holds": still_holds, "divergence": "", "relation": "",
                "what": "" if still_holds == "yes" else "f subtracts one",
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


async def _state(repo: Neo4jRepository, entry: str) -> dict[str, Any]:
    """The entry's hold, its mark, whether delivery serves it, and how many positions it has."""
    rows = await repo.query(
        f"MATCH (k:KnowledgeEntry {{fqn: $k}}) "
        f"RETURN k.{HELD_REASON} AS held, k.{LINE_UNMEASURED} AS mark, "
        f"{delivery_visibility_filter('k')} AS delivered, "
        f"COUNT {{ (k)-[:HAS_CLAIM]->(:KnowledgeClaim) }} AS positions",
        k=entry, uid="",
    )
    [row] = rows
    return dict(row)


async def _resolved(repo: Neo4jRepository, still_holds: str) -> tuple[str, dict[str, Any]]:
    """A held entry raised by the sweep, leased, answered ``still_holds`` and applied."""
    held = await _entry(repo, "held", held=True)
    report = await _sweep(repo)
    assert report.found.get(REASON_OLD_BASE) == 1, report.found
    lease = await _lease(repo, T0)
    assert [item.entry_fqn for item in lease.items] == [held], lease.items
    await _answer(repo, lease, T0 + timedelta(minutes=5), still_holds)
    [request] = await _requests(repo, held)
    return held, request


class TestTheOldBaseAsksAboutAHeldEntry:
    async def test_the_sweep_raises_it_and_the_lease_hands_it_out(self, graph: Neo4jRepository) -> None:
        """THE gap: the review's one rule left held entries out, so nothing could ever resolve one."""
        held = await _entry(graph, "held", held=True)
        await _sweep(graph)
        [request] = await _requests(graph, held)
        assert request["reasons"] == [REASON_OLD_BASE]
        assert request["line_fqn"] == MAIN
        lease = await _lease(graph, T0)
        assert [item.entry_fqn for item in lease.items] == [held]

    async def test_it_waits_until_the_line_stands_on_code_as_new_as_the_entry(self, graph: Neo4jRepository) -> None:
        """Control: an entry is written from a working tree, and older code may not hold its work yet (R-KR-01)."""
        held = await _entry(graph, "held", held=True, written="2026-12-01T13:00:00Z")
        report = await _sweep(graph)
        assert await _requests(graph, held) == []
        assert report.old_base_waiting == 1

    async def test_no_other_detection_gives_it_a_position(self, graph: Neo4jRepository) -> None:
        """Detection 0 writes a position for an entry of the line; a held entry is no line's yet — only the review's
        verdict gives it one."""
        held = await _entry(graph, "held", held=True)
        trusted = await _entry(graph, "trusted", held=False)
        await _sweep(graph)
        assert (await _state(graph, held))["positions"] == 0
        assert (await _state(graph, trusted))["positions"] == 1


class TestTheVerdictResolvesTheHold:
    async def test_an_entry_that_holds_on_the_default_line_is_released(self, graph: Neo4jRepository) -> None:
        held, request = await _resolved(graph, "yes")
        state = await _state(graph, held)
        assert state["held"] is None
        assert state["delivered"] is True
        assert state["positions"] == 1
        # The writer's line was still not measured: the mark says so, and stays findable.
        assert state["mark"] == NOT_MEASURED
        assert request["application"] == "applied"
        assert "released" in request["application_cause"]

    async def test_an_entry_that_does_not_hold_stays_held_with_the_review_s_reason(
        self, graph: Neo4jRepository,
    ) -> None:
        held, request = await _resolved(graph, "no")
        state = await _state(graph, held)
        assert state["delivered"] is False
        assert state["held"] != WRITER_REASON
        assert "does not hold on the default line" in state["held"]
        assert "c-main" in state["held"]
        assert "f subtracts one" in state["held"]
        assert state["positions"] == 1
        assert request["application"] == "applied"
        assert "stays held" in request["application_cause"]

    async def test_a_trusted_neighbour_is_reviewed_as_before(self, graph: Neo4jRepository) -> None:
        """Control: an entry that was never held is untouched by the hold's outcome."""
        trusted = await _entry(graph, "trusted", held=False)
        await _sweep(graph)
        lease = await _lease(graph, T0)
        assert [item.entry_fqn for item in lease.items] == [trusted]
        await _answer(graph, lease, T0 + timedelta(minutes=5), "yes")
        [request] = await _requests(graph, trusted)
        assert request["application"] == "applied"
        assert request["application_cause"] == ""
        assert (await _state(graph, trusted))["delivered"] is True
