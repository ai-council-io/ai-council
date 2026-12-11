"""A code task over an entry nobody checked whole is asked whole, on a real Neo4j (KC-2.35, R-KR-08).

KC-2.34: given a diff, the reviewer answers whether the change broke the entry, not whether the entry
holds — 0 of 11 entries wrong from birth found with a diff, 11 of 11 live without one. So the lease
asks a task whole — the old base's form, no commit to diff from — unless the position it lands on was
itself checked whole; the request records the form; the verdict records it on the position; and an
entry whose only verdict came from a change check is asked whole once.

Every request here travels the producer's road: raised by the sweep (or `_raise`), leased by
`lease_claim_reviews`, recorded by `record_claim_review_outcomes`, applied by `apply_answered_reviews`.

WHAT TURNS THESE RED: a change task over an entry nobody checked whole leased with its diff, its
commit or its «changed» symbols; a re-check of an entry checked whole leased whole; the form not
recorded on the request or the position; a request leased before the form existed marked whole; an
entry only a change check certified never asked whole, asked twice, or asked while a code task stands;
a whole-checked entry asked again; the journal's earlier verdicts read the wrong way round, or a second
pass rewriting what the first wrote.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.telemetry.identifiers import safe_identifier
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
from graph_service.domain.claim_reviews import (
    REASON_CHANGE_CHECKED_ONLY,
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REQUEST_COULD_NOT_REVIEW,
    PairSpec,
    Reading,
    RequestSpec,
    SweepReport,
    _raise,
    raise_pair_reviews,
    read_checked_whole_from_journal,
    sweep_claim_reviews,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from collections.abc import Mapping

    from testcontainers.community.neo4j import Neo4jContainer

PID = "77777777-7777-7777-7777-777777777777"
REPO = "66666666-6666-6666-6666-666666666666"
MAIN = f"{PID}::branch/{REPO}/main"
F = f"{PID}::python_function/m.f"
LINE_COMMITTED = "2026-10-01T12:00:00Z"
WRITTEN = "2026-09-30T00:00:00Z"
QUIET = timedelta(minutes=10)
T0 = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-08", "R-KR-07")]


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
            await _function(repo, "fp-1")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _function(repo: Neo4jRepository, fingerprint: str) -> None:
    await repo.upsert_node("Function", F, {
        "project_id": PID, "name": "f", "file_path": "ai-council/m.py", "ast_fingerprint": fingerprint,
        "start_line": 1, "end_line": 5,
    })


async def _move_line(repo: Neo4jRepository, sha: str, committed_at: str) -> None:
    await repo.query(
        "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = $sha, b.tip_committed_at = $at", b=MAIN, sha=sha,
        at=committed_at,
    )


async def _entry(repo: Neo4jRepository, name: str, *, documents: bool = True) -> str:
    """An entry of ``main`` — documenting ``f`` unless told not to — last edited before the line's
    commit."""
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": f"title of {name}", "type": "note", "content_hash": "h1",
        "content": f"{name}: `f` adds one" if documents else f"{name}: a note that names no code",
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c-main")])
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}) SET k.updated_at = datetime($at)", k=fqn, at=WRITTEN,
    )
    if documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            k=fqn, f=F,
        )
    return fqn


def _reads(**counts: int) -> dict[str, int]:
    return {safe_identifier(f"{PID}::knowledge/note/{name}"): n for name, n in counts.items()}


async def _sweep(repo: Neo4jRepository, delivered: Mapping[str, int] | None = None) -> SweepReport:
    reading = None if delivered is None else Reading(delivered)
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=QUIET, reading=reading)


async def _requests(repo: Neo4jRepository, status: str | None = "pending") -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE $status IS NULL OR r.status = $status "
        "RETURN properties(r) AS r ORDER BY r.raised_at",
        pid=PID, status=status,
    )
    return [dict(row["r"]) for row in rows]


async def _lease(repo: Neo4jRepository, run: str, at: datetime) -> Lease:
    return await lease_claim_reviews(
        repo, project_id=PID, run_id=run, limit=10, lease_for=timedelta(minutes=30), now=at,
    )


async def _answer(repo: Neo4jRepository, lease: Lease, at: datetime, still_holds: str = "yes") -> None:
    """Every code task of ``lease`` answered, recorded and applied — the producer's road."""
    outcomes = [
        ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED,
            answer_json=json.dumps({
                "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
                "still_holds": still_holds, "divergence": "", "relation": "", "what": "",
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


async def _position(repo: Neo4jRepository, entry: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (c:KnowledgeClaim {entry_fqn: $e}) RETURN properties(c) AS c", e=entry,
    )
    [row] = rows
    return dict(row["c"])


async def _changed_and_leased(repo: Neo4jRepository, entry: str, fingerprint: str, run: str, at: datetime) -> Lease:
    """The entry's code moves, the sweep raises the change, a run leases it."""
    await _function(repo, fingerprint)
    report = await _sweep(repo)
    assert report.found.get(REASON_CODE_CHANGED) == 1, report.found
    lease = await _lease(repo, run, at)
    assert [item.entry_fqn for item in lease.items] == [entry], lease.items
    return lease


class TestTheFormIsChosenAtTheLease:
    async def test_a_change_to_an_entry_nobody_checked_is_asked_whole(self, graph: Neo4jRepository) -> None:
        """THE defect: the change task told the reviewer «the code it was checked on changed» and
        «Last checked at commit <the commit it was written on>», and gave it the diff."""
        entry = await _entry(graph, "e")
        await _sweep(graph)  # the code the entry was written on, kept with no verdict
        assert (await _position(graph, entry))["verified_commit"] == "c-main"

        lease = await _changed_and_leased(graph, entry, "fp-2", "run-1", T0)

        [item] = lease.items
        assert (item.reasons, item.from_commit) == ((REASON_OLD_BASE,), "")
        assert item.symbols, "the code it speaks of is still named"
        assert not any(s.fingerprint_checked for s in item.symbols), "no symbol is «changed» since a check"
        [request] = await _requests(graph, status=None)
        assert (request["reasons"], request["asked_whole"]) == ([REASON_CODE_CHANGED], "true"), (
            "the request keeps why it was raised and records the form it was asked in"
        )

    async def test_an_entry_checked_whole_is_asked_about_its_change_with_the_diff(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "e")
        await _sweep(graph)
        await _answer(graph, await _changed_and_leased(graph, entry, "fp-2", "run-1", T0), T0)
        assert (await _position(graph, entry))["checked_whole"] == "true"

        await _move_line(graph, "c-next", "2026-10-03T00:00:00Z")
        lease = await _changed_and_leased(graph, entry, "fp-3", "run-2", T0 + timedelta(days=2))

        [item] = lease.items
        assert (item.reasons, item.from_commit) == ((REASON_CODE_CHANGED,), "c-main")
        assert [s.fingerprint_checked != s.fingerprint_now for s in item.symbols] == [True], item.symbols
        later_request = (await _requests(graph, status=None))[-1]
        assert later_request["asked_whole"] == "false"

    async def test_a_verdict_written_before_the_form_was_recorded_is_asked_whole(
        self, graph: Neo4jRepository,
    ) -> None:
        """Positions the old code wrote say nothing of the form; they are not taken as whole."""
        entry = await _entry(graph, "e")
        await _sweep(graph)
        await _answer(graph, await _changed_and_leased(graph, entry, "fp-2", "run-1", T0), T0)
        await graph.query("MATCH (c:KnowledgeClaim {entry_fqn: $e}) REMOVE c.checked_whole", e=entry)

        await _move_line(graph, "c-next", "2026-10-03T00:00:00Z")
        lease = await _changed_and_leased(graph, entry, "fp-3", "run-2", T0 + timedelta(days=2))

        assert [(i.reasons, i.from_commit) for i in lease.items] == [((REASON_OLD_BASE,), "")]


class TestTheVerdictRecordsTheForm:
    async def test_a_whole_check_and_a_later_change_check_both_leave_the_position_whole(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "e")
        await _sweep(graph)
        await _answer(graph, await _changed_and_leased(graph, entry, "fp-2", "run-1", T0), T0)
        first = await _position(graph, entry)

        await _move_line(graph, "c-next", "2026-10-03T00:00:00Z")
        later = T0 + timedelta(days=2)
        await _answer(graph, await _changed_and_leased(graph, entry, "fp-3", "run-2", later), later)

        assert (first["checked_whole"], (await _position(graph, entry))["checked_whole"]) == ("true", "true")

    async def test_a_request_leased_before_the_form_existed_leaves_it_unsaid(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "e")
        await _sweep(graph)
        lease = await _changed_and_leased(graph, entry, "fp-2", "run-1", T0)
        await graph.query("MATCH (r:ClaimReviewRequest {project_id: $pid}) REMOVE r.asked_whole", pid=PID)

        await _answer(graph, lease, T0)

        position = await _position(graph, entry)
        assert position["kind"] == "code_description"
        assert position.get("checked_whole", "") == "", "a form nobody recorded is not «whole»"


    async def test_a_pair_verdict_keeps_the_form_of_the_position_it_rewrites(self, graph: Neo4jRepository) -> None:
        new, old = await _entry(graph, "new"), await _entry(graph, "old", documents=False)
        await _sweep(graph)
        await _answer(graph, await _changed_and_leased(graph, new, "fp-2", "run-1", T0), T0)
        later = T0 + timedelta(hours=1)
        await raise_pair_reviews(
            graph, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=later,
            pairs=[PairSpec(entry_fqn=new, entry_hash="h1", other_entry_fqn=old, other_entry_hash="h1",
                            written_at=WRITTEN)],
        )
        lease = await _lease(graph, "run-p", later + timedelta(minutes=1))
        [item] = lease.items
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-p", now=later, outcomes=[ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED,
            answer_json=json.dumps({
                "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
                "divergence": "", "relation": "replaces", "what": "new says what old said, corrected",
                "grounds": [{"source": "other_entry", "ref": "", "quote": "a note"}], "checked_symbols": [],
                "form": KNOWLEDGE_REVIEW_TASK_PAIR, "entry_fqn": new, "other_entry_fqn": old,
            }, sort_keys=True),
            model="sonnet", answered_by=("claude-sonnet-5",), reviewed_hash="h1", other_reviewed_hash="h1",
            checked_sha=lease.checkout_sha, checked_committed_at=LINE_COMMITTED, passes=1,
            first_answered_by=("claude-sonnet-5",), prompt_identity="kr-1",
        )])
        await apply_answered_reviews(graph, project_id=PID, now=later)

        rows = await graph.query(
            "MATCH (c:KnowledgeClaim {entry_fqn: $e})-[:SUPERSEDES]->() RETURN c.checked_whole AS form", e=new,
        )
        assert [row["form"] for row in rows] == ["true"], "the replacing entry's position lost its form"


class TestAnEntryOnlyAChangeCheckedIsAskedWholeOnce:
    async def _change_checked(self, graph: Neo4jRepository, name: str) -> str:
        """An entry whose only verdict came from a change check — as the old code left 441 of them."""
        entry = await _entry(graph, name)
        await graph.query("MATCH (c:KnowledgeClaim {entry_fqn: $e}) SET c.checked_whole = 'false'", e=entry)
        return entry

    async def test_it_is_asked_once_per_text_and_a_whole_check_is_not(self, graph: Neo4jRepository) -> None:
        names = ("diff-only", "unsaid", "whole")
        for name in names:
            await _entry(graph, name)
        await _sweep(graph)  # positions: the code each was written on
        await graph.query(
            "MATCH (c:KnowledgeClaim {project_id: $pid}) SET c.kind = 'code_description', "
            "c.checked_whole = CASE c.entry_fqn WHEN $diff THEN 'false' WHEN $whole THEN 'true' ELSE null END",
            pid=PID, diff=f"{PID}::knowledge/note/diff-only", whole=f"{PID}::knowledge/note/whole",
        )

        report = await _sweep(graph, _reads(**{"diff-only": 3, "unsaid": 1, "whole": 9}))

        asked = {r["entry_fqn"].rsplit("/", 1)[-1]: r for r in await _requests(graph)}
        assert set(asked) == {"diff-only", "unsaid"}
        assert {tuple(r["reasons"]) for r in asked.values()} == {(REASON_CHANGE_CHECKED_ONLY,)}
        assert asked["diff-only"]["delivered"] == 3
        assert report.found == {REASON_CHANGE_CHECKED_ONLY: 2}
        assert (await _position(graph, f"{PID}::knowledge/note/unsaid"))["checked_whole"] == "false", (
            "the sweep reads the form a verdict did not say from its journal"
        )
        again = await _sweep(graph, _reads(**{"diff-only": 3, "unsaid": 1, "whole": 9}))
        assert (again.found, again.raised) == ({}, 0), "the same text asked twice"
        # Answered without a verdict (the reviewer could not review it): the text was asked — not again.
        await graph.query(
            "MATCH (r:ClaimReviewRequest {project_id: $pid}) SET r.status = $done", pid=PID,
            done=REQUEST_COULD_NOT_REVIEW,
        )
        answered = await _sweep(graph, _reads(**{"diff-only": 3, "unsaid": 1, "whole": 9}))
        assert (answered.found, answered.raised) == ({}, 0), "an answered text asked again"

    async def test_its_task_is_asked_whole(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "diff-only")
        await _sweep(graph)
        await graph.query(
            "MATCH (c:KnowledgeClaim {entry_fqn: $e}) SET c.kind = 'code_description', c.checked_whole = 'false'",
            e=entry,
        )
        await _sweep(graph, _reads(**{"diff-only": 1}))

        lease = await _lease(graph, "run-1", T0)

        assert [(i.reasons, i.from_commit) for i in lease.items] == [((REASON_OLD_BASE,), "")]

    async def test_a_standing_code_task_is_not_asked_beside(self, graph: Neo4jRepository) -> None:
        """The code task stands because the code moved — raised by an earlier pass, the same state now.
        A task standing over code that is the code checked is closed instead (KR-14), and asking whole
        is then the backlog's to do."""
        entry = await _entry(graph, "diff-only")
        await _sweep(graph)
        await graph.query(
            "MATCH (c:KnowledgeClaim {entry_fqn: $e}) SET c.kind = 'code_description', c.checked_whole = 'false'",
            e=entry,
        )
        await _function(graph, "fp-2")
        await _sweep(graph)
        assert [tuple(r["reasons"]) for r in await _requests(graph)] == [(REASON_CODE_CHANGED,)]

        report = await _sweep(graph, _reads(**{"diff-only": 1}))

        assert REASON_CHANGE_CHECKED_ONLY not in report.found
        assert [tuple(r["reasons"]) for r in await _requests(graph)] == [(REASON_CODE_CHANGED,)]


    async def test_it_waits_behind_a_change_and_follows_the_reading(self, graph: Neo4jRepository) -> None:
        """The backlog's place (R-KR-07, KR-9): among entries read alike, after the change, the most
        shown first — and a standing request takes its entry's count again when the reading moves."""
        rare, often = await self._change_checked(graph, "rare"), await self._change_checked(graph, "often")
        changed = await _entry(graph, "changed")
        await _sweep(graph)
        await graph.query(
            "MATCH (c:KnowledgeClaim) WHERE c.entry_fqn IN $e SET c.kind = 'code_description', "
            "c.checked_whole = 'false'", e=[rare, often],
        )
        await _sweep(graph, _reads(rare=1, often=5))
        await _sweep(graph, _reads(rare=40, often=5))
        assert {
            r["entry_fqn"].rsplit("/", 1)[-1]: r["delivered"] for r in await _requests(graph)
            if r["reasons"] == [REASON_CHANGE_CHECKED_ONLY]
        } == {"rare": 40, "often": 5}
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=changed, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="moved",
            reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(), delivered=1,
        )], (T0 + timedelta(hours=1)).isoformat())

        taken = []
        for n in range(3):
            lease = await lease_claim_reviews(
                graph, project_id=PID, run_id=f"r{n}", limit=1, lease_for=timedelta(minutes=30),
                now=T0 + timedelta(hours=2),
            )
            taken += [item.entry_fqn.rsplit("/", 1)[-1] for item in lease.items]

        assert taken == ["changed", "rare", "often"], (
            "all three were shown to agents: the change goes first, shown once against forty — the "
            "backlog is not news; an unread change would wait behind them (TestWhatAgentsReadIsReviewedFirst)"
        )

class TestTheJournalNamesTheFormOfEarlierVerdicts:
    async def test_a_pass_reads_each_earlier_verdict_s_form_once(self, graph: Neo4jRepository) -> None:
        """What the old code left: positions with a verdict and no form. The journal knows which
        request each verdict answered — the old base asked whole, a change with a diff."""
        changed, old = await _entry(graph, "changed"), await _entry(graph, "old", documents=False)
        await _sweep(graph)
        await _answer(graph, await _changed_and_leased(graph, changed, "fp-2", "run-1", T0), T0)
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=old, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature=REASON_OLD_BASE,
            reasons=(REASON_OLD_BASE,), not_before=T0.isoformat(),
        )], T0.isoformat())
        later = T0 + timedelta(hours=1)
        await _answer(graph, await _lease(graph, "run-2", later), later)
        # As the old code left them: no form on the requests, none on the positions.
        await graph.query("MATCH (r:ClaimReviewRequest {project_id: $pid}) REMOVE r.asked_whole", pid=PID)
        # And one leased under the new rule — its request stamped whole — whose position an older
        # applier wrote without the form (the window of a deploy).
        stamped = await _entry(graph, "stamped", documents=False)
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=stamped, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="moved",
            reasons=(REASON_CODE_CHANGED,), not_before=later.isoformat(),
        )], later.isoformat())
        latest = later + timedelta(hours=1)
        await _answer(graph, await _lease(graph, "run-3", latest), latest)
        await graph.query("MATCH (c:KnowledgeClaim {project_id: $pid}) REMOVE c.checked_whole", pid=PID)
        verdictless = await _entry(graph, "never")
        await _sweep(graph)
        hashes = {e: (await _position(graph, e))["state_hash"] for e in (changed, old)}

        first = await read_checked_whole_from_journal(graph, PID)

        assert [(await _position(graph, e))["checked_whole"] for e in (changed, old, stamped)] == [
            "false", "true", "true",
        ]
        assert (await _position(graph, verdictless)).get("checked_whole", "") == "", "no verdict, no form"
        assert {e: (await _position(graph, e))["state_hash"] for e in (changed, old)} == hashes, (
            "the stored hash is what the journal's last delta wrote — undo compares against it"
        )
        assert (first, await read_checked_whole_from_journal(graph, PID)) == (3, 0), (
            "a second pass rewrote the first's work"
        )
