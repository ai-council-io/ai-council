"""A verdict's code is signed with a commit only when the graph describes that commit (KR-66, KR-67).

What these tests do NOT cover, first:

- No git and no Temporal: which files changed between two commits is handed in, as the orchestrator
  would hand it (`CheckFinding`), and "the analysis" is the product's own write operators called in the
  analysis's order — the node writer (`Neo4jRepository.upsert_node`), the tip writer
  (`branches.upsert_branch`) and, last, the record of the commit the nodes describe
  (`described_commit.record_described_commits`). That the workflow calls the last one last, with the
  commit it analysed, is `tests/unit/test_orchestrator`'s to hold.
- An overlay's recompute is the same node writer into the overlay's scope, then the watermark
  (`branches.set_overlay_watermark`, as `FinishOverlayRecompute` calls it after the prune); the
  worker's own write and the prune are not run.
- The database clock ticks in milliseconds and cannot be set from here: `_analysis_ends` and
  `_recompute_ends` return once it has left the moment of the record, as the next write of a real
  analysis is seconds away.
- An ancestor branch's overlay is one ancestor deep here (``feat2`` cut from ``feat1``); which layer
  answers for a symbol is the signer's own read (`claims.symbols_on_line`), not set up by hand.

The race, as the smoke met it: a code task is leased on the commit its line stands on and answered;
before the answer is recorded the analysis of the next commit rewrites the line's nodes, while the tip
has not moved yet. The applier finds the line "on the commit" and signs the NEW fingerprint with the
OLD commit — the position then reads "checked on this very code", and the sweep never asks again about
code no reviewer read. The mirror order signs the old fingerprint with the new commit.

WHAT TURNS THIS RED: a fingerprint read off a node rewritten since the graph was last said to describe
a commit, signed with that commit; a fingerprint signed with a commit the graph does not describe.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import set_branch_parent, set_overlay_watermark, upsert_branch
from graph_service.domain.claim_application import apply_answered_reviews, capture_code_checks
from graph_service.domain.claim_carry import CARRY_CANDIDATE
from graph_service.domain.claim_carrying import CarryFinding, carry_claim_reviews, list_carry_candidates
from graph_service.domain.claim_confirming import RaiseFinding, confirm_raises, list_unconfirmed_raises
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_measuring import CheckFinding, complete_pending_checks, list_pending_checks
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import (
    DEFAULT_CODE_QUIET_WINDOW,
    REASON_CODE_CHANGED,
    RequestSpec,
    Serving,
    _raise,
    request_fqn,
    sweep_claim_reviews,
)
from graph_service.domain.claims import (
    UNKNOWN_FINGERPRINT,
    ClaimContent,
    ClaimOp,
    Ground,
    Provenance,
    StoredClaim,
    apply_claim_delta,
    code_check_on_line,
    stored_claim,
)
from graph_service.domain.described_commit import not_vouched, record_described_commits
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from testcontainers.community.neo4j import Neo4jContainer

PID = "66666666-6666-4666-8666-666666666666"
REPO = "66666666-0000-4000-8000-000000000066"
MAIN = f"{PID}::branch/{REPO}/main"
FEAT = f"{PID}::branch/{REPO}/feat"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat"))
M_PY = "ai-council/m.py"
M_FILE = f"file/{M_PY}"
F = "python_function/m.f"
#: ``h`` lies under ``f`` in ``m.py``: code a verdict may quote without naming it as read.
H = "python_function/m.h"
#: Fixed moments: none of them is compared with the clock.
ASKED_AT = datetime(2026, 11, 23, 6, 0, tzinfo=UTC)
P_COMMITTED_AT = "2026-11-23T05:00:00+00:00"
P2_COMMITTED_AT = "2026-11-23T06:15:00+00:00"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-13", "R-KR-30")]


@pytest_asyncio.fixture
async def graph(line_never_described: Neo4jRepository) -> Neo4jRepository:
    """One repository whose base line ``main`` stands on ``P``, analysed to the end on ``P``."""
    await _analysis_ends(line_never_described, "P")
    return line_never_described


@pytest_asyncio.fixture
async def line_never_described(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """``main`` stands on ``P`` and ``m.py`` holds ``f`` as ``P`` has it — written before an analysis
    said what its nodes describe: no analysis has ended on this line since."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo.upsert_node("Directory", f"{PID}::directory/ai-council", {
                "project_id": PID, "path": "ai-council", "name": "ai-council", "is_repository": "true",
            })
            await repo.upsert_node("File", f"{PID}::file/{M_PY}", {
                "project_id": PID, "path": M_PY, "name": "m.py", "file_fingerprint": "fp-m-at-P",
            })
            await _analysis_writes_f(repo, "fp-f-at-P")
            await repo.query(
                "MATCH (a:Entity {fqn: $a}) MATCH (b:Entity {fqn: $b}) MERGE (a)-[:DEFINES]->(b)",
                a=f"{PID}::file/{M_PY}", b=f"{PID}::{F}",
            )
            # The line moved off the tip it was born at: one still there is a snapshot nobody works on (KR-19).
            for tip, at in (("P0", "2026-11-22T05:00:00+00:00"), ("P", P_COMMITTED_AT)):
                await _branch_pass_moves_main(repo, tip, at)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _analysis_writes_f(repo: Neo4jRepository, fingerprint: str, layer: str = PID) -> None:
    """The analysis's node write: ``f`` (lines 1-3) as the commit being analysed has it."""
    await repo.upsert_node("Function", f"{layer}::{F}", {
        "project_id": layer, "name": "f", "file_path": M_PY, "ast_fingerprint": fingerprint,
        "start_line": 1, "end_line": 3,
    })


async def _analysis_writes_h(repo: Neo4jRepository, fingerprint: str) -> None:
    """The analysis's node write: ``h`` (lines 5-7) as the commit being analysed has it."""
    await repo.upsert_node("Function", f"{PID}::{H}", {
        "project_id": PID, "name": "h", "file_path": M_PY, "ast_fingerprint": fingerprint,
        "start_line": 5, "end_line": 7,
    })
    await repo.query(
        "MATCH (a:Entity {fqn: $a}) MATCH (b:Entity {fqn: $b}) MERGE (a)-[:DEFINES]->(b)",
        a=f"{PID}::file/{M_PY}", b=f"{PID}::{H}",
    )


async def _analysis_ends(repo: Neo4jRepository, analysed: str) -> None:
    """The analysis's last write: main's nodes describe ``analysed``."""
    recorded, without_base_line = await record_described_commits(repo, project_id=PID, commits={REPO: analysed})
    assert (recorded, without_base_line) == ([REPO], [])
    for _ in range(400):
        [row] = await repo.query(
            "MATCH (b:Branch {fqn: $line}) RETURN datetime() > b.described_at AS later", line=MAIN,
        )
        if row["later"]:
            return
        await asyncio.sleep(0.005)
    pytest.fail("the database clock never left the moment of the record")


async def _branch_pass_moves_main(repo: Neo4jRepository, tip: str, committed_at: str) -> None:
    """The branch pass's tip write."""
    await upsert_branch(
        repo, project_id=PID, repo_id=REPO, name="main", tip_sha=tip, tip_committed_at=committed_at,
        is_default=True, is_base=True,
    )


async def _entry(repo: Neo4jRepository, name: str = "u") -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {"project_id": PID, "title": name, "content_hash": "h1"})
    return fqn


async def _leased_code_task(repo: Neo4jRepository, entry: str, line: str = MAIN) -> tuple[str, str]:
    """A code task about ``entry`` on ``line``, raised and leased: its address and the commit it was leased on."""
    spec = RequestSpec(
        entry_fqn=entry, line_fqn=line, incarnation="1", entry_hash="h1", code_signature="sig-u",
        reasons=(REASON_CODE_CHANGED,), not_before=ASKED_AT.isoformat(),
    )
    await _raise(repo, PID, [spec], ASKED_AT.isoformat())
    fqn = request_fqn(PID, spec)
    lease = await lease_claim_reviews(
        repo, project_id=PID, run_id="run-u", limit=10, lease_for=timedelta(minutes=30),
        now=ASKED_AT + timedelta(minutes=1),
    )
    assert fqn in {item.request_fqn for item in lease.items}, "the request was leased"
    return fqn, lease.checkout_sha


async def _answer_recorded_and_applied(
    repo: Neo4jRepository, entry: str, fqn: str, checked_sha: str, *, quoted_line: int = 0, line: str = MAIN,
    read: str = "f",
) -> StoredClaim:
    """The reviewer's answer "holds, I read ``read``" (``f`` unless said) recorded, its code captured and
    the verdict applied — the producer's road. With ``quoted_line`` it also quotes that line of ``m.py``,
    placed as the worker places a quote (KR-13). Returns the position it left."""
    grounds = [
        {"source": "code", "ref": "m.py", "quote": "return x", "file": "m.py", "line": quoted_line},
    ] if quoted_line else []
    answer = {
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description", "still_holds": "yes",
        "divergence": "", "relation": "", "what": "", "checked_symbols": [read], "grounds": grounds,
        "form": "code", "entry_fqn": entry, "other_entry_fqn": "",
    }
    await record_claim_review_outcomes(
        repo, project_id=PID, run_id="run-u", now=ASKED_AT + timedelta(minutes=2), outcomes=[ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json=json.dumps(answer, sort_keys=True),
            model="sonnet", answered_by=("claude-sonnet-5",), reviewed_hash="h1", checked_sha=checked_sha,
            checked_committed_at=P_COMMITTED_AT, passes=1, first_answered_by=("claude-sonnet-5",),
            prompt_identity="kr-1", tier="agent",
        )],
    )
    await capture_code_checks(repo, project_id=PID, request_fqns=[fqn])
    report = await apply_answered_reviews(repo, project_id=PID, request_fqns=[fqn])
    assert report.states[fqn][0] == "applied", report.states
    return await _position(repo, entry, line)


async def _position(repo: Neo4jRepository, entry: str, line: str = MAIN) -> StoredClaim:
    [row] = await repo.query("MATCH (c:KnowledgeClaim {entry_fqn: $e}) RETURN properties(c) AS c", e=entry)
    return stored_claim(row["c"], line)


async def _code_tasks_standing(repo: Neo4jRepository, entry: str) -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE r.status = 'pending' AND r.entry_fqn = $e "
        "RETURN properties(r) AS r ORDER BY r.raised_at, r.fqn",
        pid=PID, e=entry,
    )
    return [dict(row["r"]) for row in rows]


async def _sweep_with_what_git_says(repo: Neo4jRepository, *changed: str) -> None:
    """One pass as the orchestrator drives it: checks the line outran are completed from git's answer
    (``changed`` — the paths that differ between the two commits), then the sweep."""
    pending, _standing = await list_pending_checks(repo, project_id=PID)
    await complete_pending_checks(repo, project_id=PID, findings=[
        CheckFinding(p.claim_fqn, p.from_sha, p.to_sha, changed_paths=tuple(changed)) for p in pending
    ])
    await sweep_claim_reviews(
        repo, project_id=PID, quiet_window=timedelta(minutes=10), code_quiet_window=DEFAULT_CODE_QUIET_WINDOW,
        serving=Serving(paused=False, active_days=0),
    )


class TestAVerdictRecordedWhileTheAnalysisRewritesTheLine:
    """The analysis of ``P2`` has rewritten ``f``; the tip still says ``P``; the answer leased on ``P``
    is recorded now."""

    async def test_the_new_fingerprint_is_not_signed_with_the_old_commit(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry)
        assert leased_on == "P"
        await _analysis_writes_f(graph, "fp-f-at-P2")

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {F: UNKNOWN_FINGERPRINT}), (
            "the reviewer read f as P has it; what the node holds now is P2's, and nobody compared it"
        )

    async def test_once_the_analysis_ended_the_sweep_asks_about_the_code_nobody_read(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry)
        await _analysis_writes_f(graph, "fp-f-at-P2")
        await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P2")
        await _sweep_with_what_git_says(graph, M_PY)

        standing = await _code_tasks_standing(graph, entry)
        assert [tuple(r["reasons"]) for r in standing] == [(REASON_CODE_CHANGED,)], (
            "f changed between P and P2 and the verdict read f: a code task stands for the entry"
        )


class TestAVerdictRecordedAfterTheTipMovedAheadOfTheAnalysis:
    """The mirror order: the branch pass moved the tip to ``P2`` before the analysis reached the nodes;
    the task is leased and answered on ``P2`` while the graph still holds ``P``'s ``f``."""

    async def test_the_old_fingerprint_is_not_signed_with_the_new_commit(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        fqn, leased_on = await _leased_code_task(graph, entry)
        assert leased_on == "P2"

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P2", {F: UNKNOWN_FINGERPRINT}), (
            "the graph still describes P: its fingerprint of f is not P2's"
        )

    async def test_a_pass_completes_the_check_only_once_the_analysis_of_the_tip_ended(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph)
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        fqn, leased_on = await _leased_code_task(graph, entry)
        await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        await _sweep_with_what_git_says(graph)
        before = await _position(graph, entry)
        await _analysis_writes_f(graph, "fp-f-at-P2")
        await _analysis_ends(graph, "P2")
        await _sweep_with_what_git_says(graph)
        after = await _position(graph, entry)

        assert dict(before.check.fingerprints) == {F: UNKNOWN_FINGERPRINT}, (
            "the graph still describes P: what it holds of f is not what the verdict on P2 read"
        )
        assert (after.check.commit, dict(after.check.fingerprints)) == ("P2", {F: "fp-f-at-P2"}), (
            "the analysis of P2 ended and git names no change between P2 and P2: the check is completed"
        )


class TestAnAnalysisThatEndsAfterTheTipMoved:
    """The analysis of ``P`` ends while the tip already stands on ``P2``: what it says the nodes
    describe is the commit it analysed, not the tip."""

    async def test_the_line_is_said_to_describe_the_commit_analysed(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P")
        fqn, leased_on = await _leased_code_task(graph, entry)
        assert leased_on == "P2"

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P2", {F: UNKNOWN_FINGERPRINT})


class TestAVerdictOnTheCommitTheGraphDescribes:
    """The control of every test above: nothing moved, and the code is signed."""

    async def test_the_fingerprint_is_signed_with_the_commit(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {F: "fp-f-at-P"})

    async def test_a_node_the_analysis_rewrote_before_it_ended_is_signed(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        await _analysis_writes_f(graph, "fp-f-at-P2")
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P2")
        fqn, leased_on = await _leased_code_task(graph, entry)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P2", {F: "fp-f-at-P2"})


class TestALineNoAnalysisEndedOnSinceTheRecordExists:
    """Old data: the line carries no described commit. It is signed on its tip, as before — an absent
    record read as "never compared" would leave every check of such a project pending."""

    async def test_the_fingerprint_is_signed_on_the_tip(self, line_never_described: Neo4jRepository) -> None:
        entry = await _entry(line_never_described)
        fqn, leased_on = await _leased_code_task(line_never_described, entry)

        claim = await _answer_recorded_and_applied(line_never_described, entry, fqn, leased_on)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {F: "fp-f-at-P"})


class TestTheRecordOfARepositoryWithNoBaseLine:
    async def test_it_is_named_and_nothing_is_written_for_it(self, graph: Neo4jRepository) -> None:
        other = "66666666-0000-4000-8000-000000000067"

        recorded, without_base_line = await record_described_commits(
            graph, project_id=PID, commits={REPO: "P", other: "X"},
        )

        lines = await graph.query("MATCH (b:Branch {project_id: $pid}) RETURN b.repo_id AS repo_id", pid=PID)
        assert (recorded, without_base_line) == ([REPO], [other])
        assert [row["repo_id"] for row in lines] == [REPO], "the record creates no line"


class TestAQuoteOfTheVerdictIsPlacedByTheSameRule:
    """The verdict read ``f`` and quoted a line of ``h`` (KR-13): the symbol holding the quote joins the
    check, and its fingerprint is the graph's word as much as ``f``'s is."""

    async def test_the_holder_of_a_quote_is_signed_only_once_the_analysis_of_the_tip_ended(
        self, graph: Neo4jRepository,
    ) -> None:
        await _analysis_writes_h(graph, "fp-h-at-P")
        await _analysis_ends(graph, "P")
        entry = await _entry(graph)
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        fqn, leased_on = await _leased_code_task(graph, entry)

        recorded = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, quoted_line=6)
        await _sweep_with_what_git_says(graph)
        before = await _position(graph, entry)
        await _analysis_writes_f(graph, "fp-f-at-P2")
        await _analysis_writes_h(graph, "fp-h-at-P2")
        await _analysis_ends(graph, "P2")
        await _sweep_with_what_git_says(graph)
        after = await _position(graph, entry)

        unknown = {F: UNKNOWN_FINGERPRINT, H: UNKNOWN_FINGERPRINT}
        assert (recorded.check.commit, dict(recorded.check.fingerprints)) == ("P2", unknown)
        assert dict(before.check.fingerprints) == unknown, (
            "a pass while the graph still describes P places no quote: what holds it there is P's h"
        )
        assert dict(after.check.fingerprints) == {F: "fp-f-at-P2", H: "fp-h-at-P2"}


async def _written_on_main(repo: Neo4jRepository, entry: str, sha: str, bound: str = F) -> None:
    """``entry`` documents ``bound`` (``f`` unless said) and is anchored on main at ``sha``: the sweep's
    detection 0 writes its position — the code it was written on, no verdict (KC-2.20)."""
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $e}), (c:Entity {fqn: $c}) MERGE (k)-[:DOCUMENTS]->(c)",
        e=entry, c=f"{PID}::{bound}",
    )
    await anchor_entry(
        repo, project_id=PID, entry_fqn=entry, anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha=sha)],
    )


class TestTheCodeAnEntryWasWrittenOnIsTakenByTheSameRule:
    """Detection 0: an entry no review has checked gets the line's code, under the line's commit, as
    what it was written on."""

    async def test_nothing_moved_and_the_code_is_taken(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        await _written_on_main(graph, entry, "P")

        await _sweep_with_what_git_says(graph)

        claim = await _position(graph, entry)
        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {F: "fp-f-at-P"})

    async def test_a_node_the_analysis_is_rewriting_is_not_taken_for_the_line_s_commit(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph)
        await _written_on_main(graph, entry, "P")
        await _analysis_writes_f(graph, "fp-f-at-P2")

        await _sweep_with_what_git_says(graph)

        claim = await _position(graph, entry)
        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {F: UNKNOWN_FINGERPRINT}), (
            "the entry was written on P's f; the node holds P2's by now"
        )

    async def test_once_the_analysis_ended_the_entry_is_asked_about_the_code_that_changed(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph)
        await _written_on_main(graph, entry, "P")
        await _analysis_writes_f(graph, "fp-f-at-P2")
        await _sweep_with_what_git_says(graph)

        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P2")
        await _sweep_with_what_git_says(graph, M_PY)

        standing = await _code_tasks_standing(graph, entry)
        assert [tuple(r["reasons"]) for r in standing] == [(REASON_CODE_CHANGED,)], (
            "f changed between P and P2 under an entry written on P: a code task stands for it"
        )


async def _analysis_writes_m_py(repo: Neo4jRepository, fingerprint: str) -> None:
    """The analysis's node write: ``m.py`` as the commit being analysed has it."""
    await repo.upsert_node("File", f"{PID}::{M_FILE}", {
        "project_id": PID, "path": M_PY, "name": "m.py", "file_fingerprint": fingerprint,
    })


class TestTheFilesUnderAnEntrysBindingAreTakenByTheSameRule:
    """Detection 0 for an entry that names no code and is bound to ``m.py`` as a whole: the file under
    the binding stands in for its code (R-KR-57), under the line's commit."""

    async def test_nothing_moved_and_the_file_is_taken(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph)
        await _written_on_main(graph, entry, "P", bound=M_FILE)

        await _sweep_with_what_git_says(graph)

        claim = await _position(graph, entry)
        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {M_FILE: "fp-m-at-P"})

    async def test_a_file_the_analysis_is_rewriting_is_not_taken_for_the_line_s_commit(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph)
        await _written_on_main(graph, entry, "P", bound=M_FILE)
        await _analysis_writes_m_py(graph, "fp-m-at-P2")

        await _sweep_with_what_git_says(graph)

        claim = await _position(graph, entry)
        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("P", {M_FILE: UNKNOWN_FINGERPRINT}), (
            "the entry was written on P's m.py; the node holds P2's by now"
        )

    async def test_once_the_analysis_ended_the_entry_is_asked_about_the_file_that_changed(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph)
        await _written_on_main(graph, entry, "P", bound=M_FILE)
        await _analysis_writes_m_py(graph, "fp-m-at-P2")
        await _sweep_with_what_git_says(graph)

        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P2")
        await _sweep_with_what_git_says(graph, M_PY)

        standing = await _code_tasks_standing(graph, entry)
        assert [tuple(r["reasons"]) for r in standing] == [(REASON_CODE_CHANGED,)], (
            "m.py changed between P and P2 under an entry bound to the whole of it: a code task stands for it"
        )


async def _verdict_that_read_h(repo: Neo4jRepository, entry: str) -> None:
    """A code verdict on main at ``P`` that READ ``h`` and quoted it; ``f`` is code its entry names that
    the verdict did not read."""
    check = await code_check_on_line(
        repo, project_id=PID, repo_id=REPO, branch="main", commit="P", text="`f` and `h` add one",
    )
    assert set(check.fingerprints) == {F, H}
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(
            kind="code_description", check=check, code_committed_at=P_COMMITTED_AT,
            written_at="2026-11-22T00:00:00+00:00", checked_whole=True, checked_symbols=(H,),
            grounds=(Ground("code", "m.py", "def h(x):"),),
        ),
        provenance=Provenance(review_run="run-1", model="claude-x"), tier="agent",
    )])
    assert not outcome.refused, outcome.refused


async def _carry_candidates_after_f_moved(repo: Neo4jRepository) -> dict[str, str]:
    """Entries whose verdict read ``h``; then ``f`` moved at ``P2``, the analysis of ``P2`` ended, the
    sweep offered the shift to the carry and git confirmed ``m.py`` changed. Returns the candidates'
    requests by entry — one name in ten is a holdout the carry never gets, so several are raised."""
    await _analysis_writes_h(repo, "fp-h-at-P")
    await _analysis_ends(repo, "P")
    entries = [await _entry(repo, f"c{i}") for i in range(12)]
    for entry in entries:
        await _verdict_that_read_h(repo, entry)
    await _analysis_writes_f(repo, "fp-f-at-P2")
    await _branch_pass_moves_main(repo, "P2", P2_COMMITTED_AT)
    await _analysis_ends(repo, "P2")
    await _sweep_with_what_git_says(repo, M_PY)
    raises, _standing = await list_unconfirmed_raises(repo, project_id=PID)
    await confirm_raises(repo, project_id=PID, findings=[
        RaiseFinding(r.request_fqn, r.from_sha, r.to_sha, changed_paths=(M_PY,)) for r in raises
    ])
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE r.status = 'pending' AND r.carry = $candidate "
        "RETURN r.entry_fqn AS entry, r.fqn AS fqn",
        pid=PID, candidate=CARRY_CANDIDATE,
    )
    candidates = {str(row["entry"]): str(row["fqn"]) for row in rows}
    assert candidates, "no carry candidate among twelve entries — the holdout share is wrong"
    return candidates


async def _carried(repo: Neo4jRepository, candidates: dict[str, str]) -> list[tuple[str, dict[str, str]]]:
    """The carry of every listed candidate with its quotes found; the positions it left."""
    listed, _standing = await list_carry_candidates(repo, project_id=PID)
    assert {c.request_fqn for c in listed} == set(candidates.values())
    report = await carry_claim_reviews(
        repo, project_id=PID, findings=[CarryFinding(c.request_fqn, True) for c in listed],
    )
    assert (report.carried, report.refused) == (len(candidates), 0)
    positions = [await _position(repo, entry) for entry in sorted(candidates)]
    return [(claim.check.commit, dict(claim.check.fingerprints)) for claim in positions]


class TestACarriedVerdictIsSignedByTheSameRule:
    """KR-12: a verdict whose code moved outside what it read is carried to the line's commit with the
    line's code as it stands."""

    async def test_nothing_moved_since_the_analysis_ended_and_the_code_is_carried(
        self, graph: Neo4jRepository,
    ) -> None:
        candidates = await _carry_candidates_after_f_moved(graph)

        carried = await _carried(graph, candidates)

        assert carried == [("P2", {F: "fp-f-at-P2", H: "fp-h-at-P"})] * len(candidates)

    async def test_a_node_the_next_analysis_is_rewriting_is_not_carried_under_the_line_s_commit(
        self, graph: Neo4jRepository,
    ) -> None:
        candidates = await _carry_candidates_after_f_moved(graph)
        await _analysis_writes_f(graph, "fp-f-at-P3")

        carried = await _carried(graph, candidates)

        assert carried == [("P2", {F: UNKNOWN_FINGERPRINT, H: "fp-h-at-P"})] * len(candidates), (
            "the verdict is carried to P2; what the node holds of f is P3's, and nobody compared it"
        )


#: A moment long before any write of these tests: a watermark that took it as its moment would read
#: every node of the overlay as written after the recompute ended.
LONG_AGO = "2026-11-01T00:00:00+00:00"


async def _feat_cut_from_main(repo: Neo4jRepository) -> None:
    """``feat``, cut from ``main``, has moved off the tip it was born at to ``S1`` (KR-19)."""
    for tip in ("cut", "S1"):
        await upsert_branch(repo, project_id=PID, repo_id=REPO, name="feat", tip_sha=tip)
    await set_branch_parent(repo, project_id=PID, repo_id=REPO, child="feat", parent="main")


async def _recompute_writes(
    repo: Neo4jRepository, path: str, f_fingerprint: str = "", *, layer: str = FEAT_OVERLAY,
) -> None:
    """The overlay recompute's node write into ``layer`` (``feat``'s unless said): the file ``path``
    the branch changed, and ``f`` in it when ``f_fingerprint`` is given."""
    await repo.upsert_node("File", f"{layer}::file/{path}", {
        "project_id": layer, "path": path, "name": path.rsplit("/", 1)[-1],
    })
    if f_fingerprint:
        await _analysis_writes_f(repo, f_fingerprint, layer)


async def _recompute_ends(
    repo: Neo4jRepository, built_for: str, *, base_sha: str = "P", at: str = "", name: str = "feat",
    repo_id: str = REPO,
) -> None:
    """The recompute's last write — the watermark (`set_overlay_watermark`, as `FinishOverlayRecompute`
    calls it): ``name``'s overlay describes ``built_for`` over main at ``base_sha``."""
    await set_overlay_watermark(
        repo, project_id=PID, repo_id=repo_id, name=name, sha=built_for, base_sha=base_sha, base_branch="main",
        at=at,
    )
    for _ in range(400):
        [row] = await repo.query(
            "MATCH (b:Branch {fqn: $line}) RETURN coalesce(datetime() > b.overlay_described_at, true) AS later",
            line=f"{PID}::branch/{repo_id}/{name}",
        )
        if row["later"]:
            return
        await asyncio.sleep(0.005)
    pytest.fail("the database clock never left the moment of the watermark")


async def _feat_built_for_s1(repo: Neo4jRepository, *, f_in_overlay: bool, at: str = "") -> None:
    """``feat``'s overlay built for ``S1`` over main at ``P``: holding ``m.py`` and ``f`` as ``S1`` has
    them when ``f_in_overlay``, else only ``o.py`` — then ``f`` is read from main's nodes."""
    await _feat_cut_from_main(repo)
    if f_in_overlay:
        await _recompute_writes(repo, M_PY, "fp-f-at-S1")
    else:
        await _recompute_writes(repo, "ai-council/o.py")
    await _recompute_ends(repo, "S1", at=at)


class TestALineWithAnOverlayIsUnderTheRule:
    """A branch line's commit is ``overlay_sha``, written by the end of the overlay's recompute — after
    the recompute wrote the overlay's nodes. A verdict recorded between the two signs the new code with
    the commit the overlay was built for; `knowledge/note/aa979e794700498c93f7c57ea9beadc2` (KR-67)."""

    async def test_a_node_the_recompute_rewrote_is_not_signed_with_the_commit_the_overlay_was_built_for(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat_built_for_s1(graph, f_in_overlay=True)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)
        assert leased_on == "S1"
        await _analysis_writes_f(graph, "fp-f-at-S2", FEAT_OVERLAY)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: UNKNOWN_FINGERPRINT}), (
            "the reviewer read f as S1 has it; the overlay's node holds S2's, and nobody compared it"
        )


class TestACommitTheOverlayWasNotBuiltFor:
    """The signer read the line before the recompute's watermark moved: what it is about to sign with is
    not the commit the overlay now describes. Through the product's road this is a race of two reads, so
    the rule is asked directly, with the line as the signer read it."""

    async def test_nothing_is_signed_with_it(self, graph: Neo4jRepository) -> None:
        await _feat_built_for_s1(graph, f_in_overlay=True)
        await _recompute_writes(graph, M_PY, "fp-f-at-S2")
        await _recompute_ends(graph, "S2")
        line_read_before = {"fqn": FEAT, "repo_id": REPO, "name": "feat", "has_overlay": True, "overlay_sha": "S1"}

        withheld = await not_vouched(graph, PID, line_read_before, "S1", {F: "fp-f-at-S2"})

        assert withheld == {F}, "the overlay describes S2 now: S2's f is not S1's"


class TestASymbolOfALineWithAnOverlayReadFromMain:
    """``feat``'s overlay does not hold ``m.py``: ``f`` is read from main's nodes, and the overlay
    describes ``S1`` only over main at ``P``."""

    async def test_a_node_main_s_analysis_rewrote_after_the_overlay_was_built_is_not_signed(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat_built_for_s1(graph, f_in_overlay=False)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)
        await _analysis_writes_f(graph, "fp-f-at-P2")

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: UNKNOWN_FINGERPRINT}), (
            "main's analysis of P2 is rewriting f; S1 over P has P's f"
        )

    async def test_main_said_to_describe_another_commit_than_the_overlay_s_base_is_not_signed(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat_built_for_s1(graph, f_in_overlay=False)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)
        await _analysis_writes_f(graph, "fp-f-at-P2")
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P2")

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: UNKNOWN_FINGERPRINT}), (
            "main's nodes describe P2; the overlay was built over P"
        )


class TestALineWithAnOverlayOnTheCodeTheGraphDescribes:
    """The controls of the overlay tests: nothing moved, and the code is signed."""

    async def test_a_node_of_the_overlay_is_signed_with_the_commit_it_was_built_for(
        self, graph: Neo4jRepository,
    ) -> None:
        # A watermark handed a moment long ago: the moment the rule compares with is the store's own.
        await _feat_built_for_s1(graph, f_in_overlay=True, at=LONG_AGO)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: "fp-f-at-S1"})

    async def test_a_node_of_main_is_signed_with_the_overlay_s_commit(self, graph: Neo4jRepository) -> None:
        await _feat_built_for_s1(graph, f_in_overlay=False)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: "fp-f-at-P"})

    async def test_a_branch_with_no_overlay_is_signed_on_its_tip(self, graph: Neo4jRepository) -> None:
        await _feat_cut_from_main(graph)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)
        assert leased_on == "S1"

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: "fp-f-at-P"})


class TestAnOverlayBuiltBeforeItsMomentWasWritten:
    """Old data: the watermark carries no moment. The overlay's layer is signed as before — an absent
    moment read as "never compared" would leave every check on such a line pending."""

    async def test_a_node_of_the_overlay_is_signed_as_before(self, graph: Neo4jRepository) -> None:
        await _feat_built_for_s1(graph, f_in_overlay=True)
        await graph.query("MATCH (b:Branch {fqn: $line}) REMOVE b.overlay_described_at", line=FEAT)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT)
        await _analysis_writes_f(graph, "fp-f-at-S2", FEAT_OVERLAY)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: "fp-f-at-S2"})

    async def test_a_node_of_a_main_no_analysis_described_is_signed_as_before(
        self, line_never_described: Neo4jRepository,
    ) -> None:
        await _feat_built_for_s1(line_never_described, f_in_overlay=False)
        entry = await _entry(line_never_described)
        fqn, leased_on = await _leased_code_task(line_never_described, entry, FEAT)
        await _analysis_writes_f(line_never_described, "fp-f-at-P2")

        claim = await _answer_recorded_and_applied(line_never_described, entry, fqn, leased_on, line=FEAT)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("S1", {F: "fp-f-at-P2"})


FEAT1_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat1"))
FEAT2 = f"{PID}::branch/{REPO}/feat2"
FEAT2_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat2"))


async def _cut(repo: Neo4jRepository, name: str, parent: str, tip: str, *, repo_id: str = REPO) -> None:
    """``name``, cut from ``parent``, has moved off the tip it was born at to ``tip`` (KR-19)."""
    for at in ("cut", tip):
        await upsert_branch(repo, project_id=PID, repo_id=repo_id, name=name, tip_sha=at)
    await set_branch_parent(repo, project_id=PID, repo_id=repo_id, child=name, parent=parent)


async def _feat2_cut_from_feat1(repo: Neo4jRepository, *, feat1_rewrites_f_before_feat2_is_built: bool = False) -> None:
    """``feat1``, cut from main and not merged, its overlay built for ``S1`` holding ``m.py`` and ``f``
    as ``S1`` has them; ``feat2``, cut from ``feat1`` and not merged, its overlay built for ``T1``
    holding only ``o.py`` — so ``f`` is read from ``feat1``'s overlay (`visibility.read_layers`).
    With ``feat1_rewrites_f_before_feat2_is_built``, ``feat1``'s next recompute rewrites ``f`` while
    ``feat2``'s is under way, and ``feat2``'s watermark lands after that write."""
    await _cut(repo, "feat1", "main", "S1")
    await _recompute_writes(repo, M_PY, "fp-f-at-S1", layer=FEAT1_OVERLAY)
    await _recompute_ends(repo, "S1", name="feat1")
    await _cut(repo, "feat2", "feat1", "T1")
    await _recompute_writes(repo, "ai-council/o.py", layer=FEAT2_OVERLAY)
    if feat1_rewrites_f_before_feat2_is_built:
        await _analysis_writes_f(repo, "fp-f-at-S2", FEAT1_OVERLAY)
    await _recompute_ends(repo, "T1", name="feat2")


class TestASymbolOfALineReadFromAnAncestorsOverlay:
    """``feat2``'s overlay does not hold ``m.py``; ``feat1``'s does. ``feat1``'s recompute writes its
    nodes and, last, its own watermark — a verdict on ``feat2`` recorded between the two signs the new
    code with ``feat2``'s commit (`knowledge/note/b3dfff7a8437417e8d8829d094dc719d`, KR-69)."""

    async def test_a_node_the_ancestor_s_recompute_rewrote_is_not_signed_with_the_line_s_commit(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat2_cut_from_feat1(graph)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT2)
        assert leased_on == "T1"
        await _analysis_writes_f(graph, "fp-f-at-S2", FEAT1_OVERLAY)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT2)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("T1", {F: UNKNOWN_FINGERPRINT}), (
            "feat2 reads f from feat1's overlay; feat1's recompute is rewriting it, and nobody compared it"
        )

    async def test_the_ancestor_s_layer_is_judged_by_the_ancestor_s_moment_not_the_line_s(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat2_cut_from_feat1(graph, feat1_rewrites_f_before_feat2_is_built=True)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT2)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT2)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("T1", {F: UNKNOWN_FINGERPRINT}), (
            "f was rewritten after feat1's watermark, before feat2's: feat1's overlay does not describe it yet"
        )

    async def test_a_node_of_the_ancestor_s_overlay_at_rest_is_signed(self, graph: Neo4jRepository) -> None:
        await _feat2_cut_from_feat1(graph)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT2)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT2)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("T1", {F: "fp-f-at-S1"})

    async def test_an_ancestor_s_overlay_built_before_its_moment_was_written_is_signed_as_before(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat2_cut_from_feat1(graph)
        await graph.query(
            "MATCH (b:Branch {fqn: $line}) REMOVE b.overlay_described_at", line=f"{PID}::branch/{REPO}/feat1",
        )
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT2)
        await _analysis_writes_f(graph, "fp-f-at-S2", FEAT1_OVERLAY)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT2)

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("T1", {F: "fp-f-at-S2"})


#: A second repository of the project. Both repositories' base lines are named ``main`` (ADR-046: a
#: branch name is not an identity), and the line with an overlay is in this one.
REPO_B = "66666666-0000-4000-8000-000000000068"
FEAT_B = f"{PID}::branch/{REPO_B}/feat"
FEAT_B_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO_B, "feat"))
N_PY = "b-repo/n.py"
G = "python_function/n.g"


async def _analysis_writes_g(repo: Neo4jRepository, fingerprint: str) -> None:
    """Repository B's analysis's node write: ``g`` in ``n.py`` as the commit being analysed has it."""
    await repo.upsert_node("Function", f"{PID}::{G}", {
        "project_id": PID, "name": "g", "file_path": N_PY, "ast_fingerprint": fingerprint,
        "start_line": 1, "end_line": 3,
    })


async def _analysis_of_ends(repo: Neo4jRepository, repo_id: str, analysed: str) -> None:
    """An analysis of ``repo_id`` ends: its base line's nodes describe ``analysed``."""
    recorded, _without_base_line = await record_described_commits(
        repo, project_id=PID, commits={repo_id: analysed},
    )
    assert recorded == [repo_id]
    for _ in range(400):
        [row] = await repo.query(
            "MATCH (b:Branch {fqn: $line}) RETURN datetime() > b.described_at AS later",
            line=f"{PID}::branch/{repo_id}/main",
        )
        if row["later"]:
            return
        await asyncio.sleep(0.005)
    pytest.fail("the database clock never left the moment of the record")


async def _feat_of_repository_b(repo: Neo4jRepository) -> None:
    """Repository B: ``main`` on ``Q``, analysed to the end on ``Q``, ``n.py`` holding ``g``; ``feat``
    cut from it, its overlay built for ``U1`` over main at ``Q`` holding only ``o.py`` — so ``g`` is
    read from the base line's nodes. Repository A's ``main`` describes ``P`` (the ``graph`` fixture)."""
    await repo.upsert_node("Directory", f"{PID}::directory/b-repo", {
        "project_id": PID, "path": "b-repo", "name": "b-repo", "is_repository": "true",
    })
    await repo.upsert_node("File", f"{PID}::file/{N_PY}", {
        "project_id": PID, "path": N_PY, "name": "n.py", "file_fingerprint": "fp-n-at-Q",
    })
    await _analysis_writes_g(repo, "fp-g-at-Q")
    await repo.query(
        "MATCH (a:Entity {fqn: $a}) MATCH (b:Entity {fqn: $b}) MERGE (a)-[:DEFINES]->(b)",
        a=f"{PID}::file/{N_PY}", b=f"{PID}::{G}",
    )
    for tip, at in (("Q0", "2026-11-22T05:00:00+00:00"), ("Q", P_COMMITTED_AT)):
        await upsert_branch(
            repo, project_id=PID, repo_id=REPO_B, name="main", tip_sha=tip, tip_committed_at=at,
            is_default=True, is_base=True,
        )
    await _analysis_of_ends(repo, REPO_B, "Q")
    await _cut(repo, "feat", "main", "U1", repo_id=REPO_B)
    await _recompute_writes(repo, "b-repo/o.py", layer=FEAT_B_OVERLAY)
    await _recompute_ends(repo, "U1", base_sha="Q", name="feat", repo_id=REPO_B)


class TestTheBaseLineOfAnOverlayIsTheOneInItsOwnRepository:
    """The overlay's base line is sought by the name its watermark recorded — ``main`` — and two
    repositories of the project both have one. A symbol read from under the overlay is judged by the
    ``main`` of the line's own repository."""

    async def test_a_symbol_of_its_base_line_at_rest_is_signed(self, graph: Neo4jRepository) -> None:
        await _feat_of_repository_b(graph)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT_B)
        assert leased_on == "U1"

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT_B, read="g")

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("U1", {G: "fp-g-at-Q"}), (
            "B's main describes Q, the overlay was built over Q, g is at rest: A's main says nothing here"
        )

    async def test_the_other_repository_s_main_describing_another_commit_changes_nothing(
        self, graph: Neo4jRepository,
    ) -> None:
        await _feat_of_repository_b(graph)
        await _branch_pass_moves_main(graph, "P2", P2_COMMITTED_AT)
        await _analysis_ends(graph, "P2")
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT_B)

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT_B, read="g")

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("U1", {G: "fp-g-at-Q"})

    async def test_a_node_its_own_main_s_analysis_rewrote_is_not_signed_whatever_the_other_main_says(
        self, graph: Neo4jRepository,
    ) -> None:
        # Repository A is a fork of B registered as a repository of its own (two remotes are two
        # repositories): its main may describe the very commit B's overlay was built over — and here
        # its analysis ends after B's analysis rewrote g, so only B's own record can withhold g.
        await _feat_of_repository_b(graph)
        entry = await _entry(graph)
        fqn, leased_on = await _leased_code_task(graph, entry, FEAT_B)
        await _analysis_writes_g(graph, "fp-g-at-Q2")
        await _analysis_of_ends(graph, REPO, "Q")

        claim = await _answer_recorded_and_applied(graph, entry, fqn, leased_on, line=FEAT_B, read="g")

        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("U1", {G: UNKNOWN_FINGERPRINT}), (
            "B's analysis is rewriting g after the overlay was built over Q; A's record is not B's"
        )
