"""The old base against a real Neo4j (ADR-195, amendment KC-3.1, R-KR-07): an entry of a base line no
review has given a verdict is asked about once, against the code as it is — the most delivered first.

WHAT TURNS THESE RED: the old base raised without the delivery counts, or in another order; history
(ticket entries, changelogs), an entry waiting for its work, an entry with a verdict or one review set
aside (R-KR-49) raised at all; an entry asked before its line's code is as new as its text; the same
text asked twice, or a new text not asked; the per-pass bound not holding, or the remainder unnamed;
a standing request not following the reading; a code task this pass raises set aside by the old base;
the queue taking the old base before a change, or not the most delivered first; a request of any reason
raised without its weight, or not following the reading; the queue taking a change nobody read before
an entry the hook showed whole (KR-9); a pair taken before a code task of the same weight class, or
the old base before a pair (KR-23).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.telemetry.identifiers import safe_identifier
from graph_service.domain import claim_reviews
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_review_queue import (
    knowledge_review_queue,
    lease_claim_reviews,
    request_claim_reviews,
)
from graph_service.domain.claim_reviews import (
    OLD_BASE_UNORDERED,
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REASON_SIMILAR_ENTRY,
    REQUEST_COULD_NOT_REVIEW,
    REQUEST_OBSOLETE,
    Reading,
    RequestSpec,
    SweepReport,
    _raise,
    sweep_claim_reviews,
)
from graph_service.domain.claims import (
    ClaimContent,
    ClaimKind,
    ClaimOp,
    CodeCheck,
    Supersession,
    apply_claim_delta,
)
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.domain.uncommitted import STATE_READ
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from collections.abc import Mapping

    from testcontainers.community.neo4j import Neo4jContainer

PID = "55555555-5555-5555-5555-555555555555"
REPO = "44444444-4444-4444-4444-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
F = f"{PID}::python_function/m.f"
#: The line's commit, and an edit older than it — the entry's text is no newer than the code.
LINE_COMMITTED = "2026-10-01T12:00:00Z"
WRITTEN = "2026-09-30T00:00:00Z"
QUIET = timedelta(minutes=10)
CODE, PAIR = KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-07", "R-KR-49")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """The base line ``main`` at a known commit; ``m.py`` holds ``f``."""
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


async def _entry(
    repo: Neo4jRepository, name: str, *, written: str = WRITTEN, documents: bool = False,
    **props: Any,  # noqa: ANN401
) -> str:
    """An entry of ``main``, last edited at ``written`` — stamped after the node is written, which
    stamps its own time (`upsert_node`)."""
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": f"title of {name}", "type": "note", "content_hash": "h1",
        "content": f"{name}: `f` adds one", **props,
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c-main")])
    if documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            k=fqn, f=F,
        )
    await _written(repo, fqn, written)
    return fqn


async def _written(repo: Neo4jRepository, entry: str, at: str, content_hash: str | None = None) -> None:
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.updated_at = datetime($at), "
        "k.content_hash = coalesce($h, k.content_hash)",
        f=entry, at=at, h=content_hash,
    )


def _reads(**counts: int) -> dict[str, int]:
    """Delivery counts as telemetry keeps them: by the hashed address."""
    return {safe_identifier(f"{PID}::knowledge/note/{name}"): n for name, n in counts.items()}


async def _sweep(repo: Neo4jRepository, delivered: Mapping[str, int] | None) -> SweepReport:
    reading = None if delivered is None else Reading(delivered)
    return await sweep_claim_reviews(repo, project_id=PID, quiet_window=QUIET, reading=reading)


async def _old_base(repo: Neo4jRepository, status: str | None = "pending") -> dict[str, dict[str, Any]]:
    """The old-base requests of the project, by entry name."""
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE $reason IN r.reasons "
        "AND ($status IS NULL OR r.status = $status) RETURN properties(r) AS r",
        pid=PID, reason=REASON_OLD_BASE, status=status,
    )
    return {str(row["r"]["entry_fqn"]).rsplit("/", 1)[-1]: dict(row["r"]) for row in rows}


async def _verdict(
    repo: Neo4jRepository, entry: str, kind: ClaimKind | Literal[""], *, supersedes: str = "",
) -> str:
    """A position on ``main`` as the applier writes one: a code verdict, or a pair's position with no
    kind that may supersede another."""
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1",
        content=ClaimContent(kind=kind, check=CodeCheck(commit="c-main" if kind else "")),
        supersedes=(Supersession(supersedes, "c-main"),) if supersedes else (),
    )])
    assert not outcome.refused, outcome.refused
    return outcome.applied[0].claim_fqn


class TestWhatTheOldBaseIs:
    async def test_each_entry_with_no_verdict_is_asked_once_with_its_count(self, graph: Neo4jRepository) -> None:
        for name in ("read", "most", "never"):
            await _entry(graph, name)

        report = await _sweep(graph, _reads(read=5, most=50))

        assert report.found == {REASON_OLD_BASE: 3}
        assert (report.raised, report.old_base_left, report.old_base_waiting, report.old_base_skipped) == (3, 0, 0, "")
        asked = await _old_base(graph)
        assert {name: r["delivered"] for name, r in asked.items()} == {"read": 5, "most": 50, "never": 0}
        assert {(r["task"], tuple(r["reasons"]), r["code_signature"], r["entry_hash"]) for r in asked.values()} == {
            ("code", (REASON_OLD_BASE,), REASON_OLD_BASE, "h1"),
        }
        again = await _sweep(graph, _reads(read=5, most=50))
        assert (again.found, again.raised, again.already) == ({}, 0, 0), "the same text was asked twice"

    async def test_history_waiting_work_and_verdicts_are_not_the_old_base(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "plain")
        await _entry(graph, "ticket", provenance_source=SOURCE_DISTILL)
        await _entry(graph, "changelog", type="changelog")
        # Waits for a file it is ABOUT — one it documents (`uncommitted.ABOUT_COLUMNS`): a file it is not
        # about is dropped from the mark by the sweep's landing step, and the entry reads as landed.
        await _entry(
            graph, "waiting", documents=True,
            uncommitted_state=STATE_READ, uncommitted_files='{"ai-council/m.py": {}}',
        )
        checked = await _entry(graph, "checked")
        await _verdict(graph, checked, "code_description")

        await _sweep(graph, _reads())

        assert set(await _old_base(graph)) == {"plain"}

    async def test_an_entry_a_pair_task_marked_replaced_is_not_asked_and_its_replacement_is(
        self, graph: Neo4jRepository,
    ) -> None:
        """Found live on the first pass (2026-10-09): a pair verdict «replaced» leaves the replaced
        entry's position with no kind — still a verdict, and R-KR-49 says it is not asked again."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        replaced = await _verdict(graph, old, "")
        await _verdict(graph, new, "", supersedes=replaced)

        report = await _sweep(graph, _reads(old=9, new=1))

        assert set(await _old_base(graph, status=None)) == {"new"}
        assert report.closed == 0, "a request raised only to be closed in the same pass"

    async def test_an_entry_newer_than_the_line_s_code_waits_for_newer_code(self, graph: Neo4jRepository) -> None:
        """R-KR-01 stays: the line may not hold what an entry edited after its commit describes."""
        await _entry(graph, "older")
        newer = await _entry(graph, "newer", written="2026-10-02T00:00:00Z")

        report = await _sweep(graph, _reads())

        assert (set(await _old_base(graph)), report.old_base_waiting) == ({"older"}, 1)
        await graph.query(
            "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c-next', b.tip_committed_at = '2026-10-03T00:00:00Z'",
            b=MAIN,
        )
        await _sweep(graph, _reads())
        assert newer.rsplit("/", 1)[-1] in await _old_base(graph)

    async def test_a_branch_s_own_entry_is_not_the_old_base(self, graph: Neo4jRepository) -> None:
        """The old base is a base line's: a branch's entry is checked when its branch merges."""
        await upsert_branch(
            graph, project_id=PID, repo_id=REPO, name="feat", tip_sha="c-feat", tip_committed_at=LINE_COMMITTED,
        )
        fqn = f"{PID}::knowledge/note/on-feat"
        await graph.upsert_node("KnowledgeEntry", fqn, {
            "project_id": PID, "title": "on feat", "type": "note", "content_hash": "h1", "content": "x",
        })
        await anchor_entry(graph, project_id=PID, entry_fqn=fqn,
                           anchors=[BranchAnchor(repo_id=REPO, branch="feat", commit_sha="c-feat")])
        await _written(graph, fqn, WRITTEN)
        await graph.query(
            "MATCH (b:Branch {fqn: $b}) SET b.overlay_computed_at = '2026-10-01T12:00:00Z', "
            "b.overlay_sha = 'c-feat'", b=f"{PID}::branch/{REPO}/feat",
        )

        await _sweep(graph, _reads(**{"on-feat": 9}))

        assert await _old_base(graph) == {}

    async def test_a_line_whose_commit_time_is_unknown_asks_nothing(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "a")
        await graph.query("MATCH (b:Branch {fqn: $b}) REMOVE b.tip_committed_at", b=MAIN)

        report = await _sweep(graph, _reads())

        assert (await _old_base(graph), report.old_base_waiting) == ({}, 1)


class TestHowItIsAsked:
    async def test_no_counts_no_old_base_and_the_pass_says_why(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "a")

        report = await _sweep(graph, None)

        assert (report.found, report.old_base_skipped, await _old_base(graph)) == ({}, OLD_BASE_UNORDERED, {})

    async def test_a_pass_takes_the_most_delivered_and_names_the_rest(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(claim_reviews, "OLD_BASE_ENTRIES_PER_PASS", 2)
        await _entry(graph, "least")
        await _entry(graph, "most")
        # Read alike; the one edited longest ago sorts LAST by name, so only its edit puts it first.
        await _entry(graph, "z-edited-long-ago", written="2026-09-29T00:00:00Z")
        await _entry(graph, "a-edited-lately")
        reads = _reads(least=1, most=30, **{"z-edited-long-ago": 7, "a-edited-lately": 7})

        first = await _sweep(graph, reads)

        assert (set(await _old_base(graph)), first.old_base_left) == ({"most", "z-edited-long-ago"}, 2), (
            "the most delivered first, and of two read alike the one edited longest ago"
        )
        second = await _sweep(graph, reads)
        assert (set(await _old_base(graph)), second.old_base_left) == (
            {"most", "z-edited-long-ago", "a-edited-lately", "least"}, 0,
        )

    async def test_a_standing_request_follows_the_reading(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "a")
        await _entry(graph, "b")
        await _sweep(graph, _reads(a=10, b=1))

        await _sweep(graph, _reads(a=10, b=40))

        assert {name: r["delivered"] for name, r in (await _old_base(graph)).items()} == {"a": 10, "b": 40}

    async def test_an_answered_text_is_not_asked_again_and_an_edited_one_is(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _sweep(graph, _reads())
        await graph.query(
            "MATCH (r:ClaimReviewRequest {project_id: $pid}) SET r.status = $done", pid=PID,
            done=REQUEST_COULD_NOT_REVIEW,
        )
        assert (await _sweep(graph, _reads())).found == {}, "a reviewer's answer is not asked again"

        await _written(graph, entry, WRITTEN, content_hash="h2")
        await _sweep(graph, _reads())

        assert (await _old_base(graph))["a"]["entry_hash"] == "h2"

    async def test_a_code_task_of_the_same_pass_is_the_one_question(self, graph: Neo4jRepository) -> None:
        """The pass that finds an entry's code moved raises the change; it does not also raise the
        old-base question, whose raise would set the code task aside. Nobody read this entry whole,
        so the lease asks the change whole, with no diff (KC-2.35) — one question either way."""
        await _entry(graph, "moved", documents=True)
        await _sweep(graph, None)  # the code the entry was written on, kept with no verdict
        await _function(graph, "fp-2")

        report = await _sweep(graph, _reads(moved=3))

        assert report.found == {REASON_CODE_CHANGED: 1}
        await _sweep(graph, _reads(moved=3))  # and the next pass, with the code task standing
        rows = await graph.query(
            "MATCH (r:ClaimReviewRequest {project_id: $pid}) RETURN r.reasons AS reasons, r.status AS status",
            pid=PID,
        )
        assert [(tuple(r["reasons"]), r["status"]) for r in rows] == [((REASON_CODE_CHANGED,), "pending")]

    async def test_a_standing_code_task_this_pass_does_not_find_is_kept(self, graph: Neo4jRepository) -> None:
        """A code task raised earlier stands — its code moved back since, so no detection finds it
        this pass — and the old base does not ask the same entry again: that raise would set the code
        task, and its diff, aside."""
        entry = await _entry(graph, "standing")
        await _raise(graph, PID, [RequestSpec(
            entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="earlier",
            reasons=(REASON_CODE_CHANGED,), not_before=datetime.now(UTC).isoformat(),
        )], datetime.now(UTC).isoformat())

        report = await _sweep(graph, _reads(standing=4))

        assert report.found == {}
        rows = await graph.query(
            "MATCH (r:ClaimReviewRequest {project_id: $pid}) RETURN r.reasons AS reasons, r.status AS status",
            pid=PID,
        )
        assert [(tuple(r["reasons"]), r["status"]) for r in rows] == [((REASON_CODE_CHANGED,), "pending")]

    async def test_a_standing_old_base_request_is_set_aside_by_a_move(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "moved", documents=True)
        await _sweep(graph, _reads(moved=3))
        await _function(graph, "fp-2")

        await _sweep(graph, _reads(moved=3))

        assert (await _old_base(graph, status=REQUEST_OBSOLETE))["moved"]["obsoleted_by"]


async def _taken(repo: Neo4jRepository, at: datetime, runs: int) -> list[str]:
    """What the queue hands out, one request a run, by entry name."""
    taken: list[str] = []
    for n in range(runs):
        lease = await lease_claim_reviews(
            repo, project_id=PID, run_id=f"r{n}", limit=1, lease_for=timedelta(minutes=30), now=at,
        )
        taken += [item.entry_fqn.rsplit("/", 1)[-1] for item in lease.items]
    return taken


async def _code_task(repo: Neo4jRepository, name: str, at: datetime) -> None:
    """A change found for ``name`` — raised as the sweep raises one, before any weight was read."""
    await _raise(repo, PID, [RequestSpec(
        entry_fqn=f"{PID}::knowledge/note/{name}", line_fqn=MAIN, incarnation="1", entry_hash="h1",
        code_signature=f"sig-{name}", reasons=(REASON_CODE_CHANGED,), not_before=at.isoformat(),
    )], at.isoformat())


async def _pair_task(repo: Neo4jRepository, newer: str, older: str, at: datetime) -> None:
    """A pair about ``newer`` and ``older`` — raised as `raise_pair_reviews` raises one, timed from ``at``."""
    await _raise(repo, PID, [RequestSpec(
        entry_fqn=f"{PID}::knowledge/note/{newer}", line_fqn=MAIN, incarnation="1", entry_hash="h1",
        code_signature="", reasons=(REASON_SIMILAR_ENTRY,), not_before=at.isoformat(), event_at=at.isoformat(),
        task=KNOWLEDGE_REVIEW_TASK_PAIR, other_entry_fqn=f"{PID}::knowledge/note/{older}", other_entry_hash="h1",
    )], at.isoformat())


async def _taken_with_task(repo: Neo4jRepository, at: datetime, runs: int) -> list[tuple[str, str]]:
    """What the queue hands out, one request a run, as (entry name, its task) — not its reasons: a first
    check of an entry is handed out as asked whole (KC-2.35), whatever it was raised for."""
    taken: list[tuple[str, str]] = []
    for n in range(runs):
        lease = await lease_claim_reviews(
            repo, project_id=PID, run_id=f"k{n}", limit=1, lease_for=timedelta(minutes=30), now=at,
        )
        taken += [(item.entry_fqn.rsplit("/", 1)[-1], item.task) for item in lease.items]
    return taken


async def _weights(repo: Neo4jRepository) -> dict[str, Any]:
    """Every standing request's weight, by entry name — None where none was ever written."""
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE r.status = 'pending' "
        "RETURN r.entry_fqn AS entry, r.delivered AS delivered",
        pid=PID,
    )
    return {str(row["entry"]).rsplit("/", 1)[-1]: row["delivered"] for row in rows}


class TestWhatAgentsReadIsReviewedFirst:
    """KR-9: the queue takes what a person asked for, then what the hook showed agents whole or quoted
    lately (a weight above 0), then the rest; inside each, a change before the base's backlog, the
    most shown first, the oldest change. The weight is on EVERY request and follows the reading."""

    pytestmark = pytest.mark.requirement("R-KR-07", "R-KR-53")

    async def test_a_read_entry_goes_before_a_change_nobody_read(self, graph: Neo4jRepository) -> None:
        for name in ("read", "changed"):
            await _entry(graph, name)
        now = datetime.now(UTC)
        await _code_task(graph, "changed", now - timedelta(hours=1))
        await _sweep(graph, _reads(read=5))

        assert await _taken(graph, now + timedelta(hours=2), runs=2) == ["read", "changed"], (
            "the old base the hook showed five times goes before a change nobody was shown"
        )

    async def test_control_at_equal_weight_a_change_goes_before_the_old_base(self, graph: Neo4jRepository) -> None:
        for name in ("read", "changed"):
            await _entry(graph, name)
        now = datetime.now(UTC)
        await _code_task(graph, "changed", now - timedelta(hours=1))
        await _sweep(graph, _reads(read=3, changed=3))

        assert await _taken(graph, now + timedelta(hours=2), runs=2) == ["changed", "read"]

    async def test_a_person_s_request_first_then_the_most_shown(self, graph: Neo4jRepository) -> None:
        for name in ("rare", "often", "asked"):
            await _entry(graph, name)
        await _sweep(graph, _reads(rare=2, often=90))
        now = datetime.now(UTC)
        await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/asked"], requested_by="u", now=now,
        )

        assert await _taken(graph, now + timedelta(hours=2), runs=3) == ["asked", "often", "rare"]

    async def test_every_standing_request_carries_its_entry_s_weight_and_follows_the_reading(
        self, graph: Neo4jRepository,
    ) -> None:
        for name in ("changed", "base"):
            await _entry(graph, name)
        await _code_task(graph, "changed", datetime.now(UTC))

        await _sweep(graph, _reads(changed=4, base=2))
        assert await _weights(graph) == {"changed": 4, "base": 2}, "a change is weighed as the backlog is"

        await _sweep(graph, _reads(changed=7))
        assert await _weights(graph) == {"changed": 7, "base": 0}, "the weight follows the reading"

        await _sweep(graph, None)
        assert await _weights(graph) == {"changed": 7, "base": 0}, (
            "weights that could not be read are not «nobody read anything»: nothing is rewritten"
        )

    async def test_a_request_is_raised_carrying_its_weight(self, graph: Neo4jRepository) -> None:
        """Not only rewritten by the next pass: the pass that raises a change writes its weight."""
        await _entry(graph, "moved", documents=True)
        await _sweep(graph, None)  # the code the entry was written on, kept with no verdict
        await _function(graph, "fp-2")

        report = await _sweep(graph, _reads(moved=3))

        assert report.found == {REASON_CODE_CHANGED: 1}
        assert await _weights(graph) == {"moved": 3}

    async def test_a_pair_task_is_raised_with_the_weight_its_spec_carries(self, graph: Neo4jRepository) -> None:
        """The pair's spec carries the weight of the entry it asks about (`raise_pair_candidates` sets it
        once the pair is turned newer first — held in the neighbours' file); the request is raised with it."""
        older = await _entry(graph, "older", written="2026-09-01T00:00:00Z")
        newer = await _entry(graph, "newer", written="2026-09-20T00:00:00Z")
        [line] = await graph.query("MATCH (b:Branch {fqn: $f}) RETURN properties(b) AS b", f=MAIN)

        await claim_reviews.raise_pair_reviews(
            graph, project_id=PID, line=line["b"], quiet_window=QUIET,
            pairs=[claim_reviews.PairSpec(
                entry_fqn=newer, entry_hash="h1", other_entry_fqn=older, other_entry_hash="h1",
                written_at="2026-09-20T00:00:00Z", other_written_at="2026-09-01T00:00:00Z", delivered=6,
            )],
        )

        assert await _weights(graph) == {"newer": 6}, "the pair asks about the newer entry, weighed by it"

    async def test_the_queue_says_how_many_waiting_were_read_and_over_which_days(
        self, graph: Neo4jRepository,
    ) -> None:
        for name in ("rare", "often", "nobody"):
            await _entry(graph, name)
        await sweep_claim_reviews(graph, project_id=PID, quiet_window=QUIET, reading=Reading(_reads(), 14))
        before = await knowledge_review_queue(graph, project_id=PID)

        await sweep_claim_reviews(
            graph, project_id=PID, quiet_window=QUIET, reading=Reading(_reads(rare=2, often=90), 14),
        )
        after = await knowledge_review_queue(graph, project_id=PID)

        assert (before.waiting, before.read_waiting, before.read_window_days) == (3, 0, 14)
        assert (after.waiting, after.read_waiting, after.read_window_days) == (3, 2, 14)

    async def test_control_before_any_sweep_read_a_window_the_queue_names_none(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "a")
        await _sweep(graph, _reads(a=1))

        queue = await knowledge_review_queue(graph, project_id=PID)

        assert (queue.read_waiting, queue.read_window_days) == (1, 0), (
            "a sweep that named no window (an older orchestrator) leaves the days unsaid, not invented"
        )


class TestACodeTaskGoesBeforeAPair:
    """KR-23: inside a weight class a code task goes before a pair — whether the entry still holds against
    its code comes before whether two entries say the same thing. Then, as before, the base's backlog; a
    person's request before everything.

    2026-10-28 on the stand the order did not tell the two apart, and pairs — 70 % of what was raised —
    took 119 of the day's 128 slots for live requests: 9 code tasks were answered, against 63–101 a day
    the week before."""

    pytestmark = pytest.mark.requirement("R-KR-07", "R-KR-53")

    async def test_a_code_task_goes_before_a_pair_shown_more_and_raised_earlier_and_the_backlog_after_both(
        self, graph: Neo4jRepository,
    ) -> None:
        for name in ("changed", "older", "base"):
            await _entry(graph, name)
        await _entry(graph, "newer", written="2026-09-30T06:00:00Z")
        now = datetime.now(UTC)
        await _code_task(graph, "changed", now - timedelta(hours=1))
        await _pair_task(graph, "newer", "older", now - timedelta(days=3))
        await _sweep(graph, _reads(changed=2, newer=9, base=20))

        taken = await _taken_with_task(graph, now + timedelta(hours=2), runs=3)

        assert taken == [("changed", CODE), ("newer", PAIR), ("base", CODE)], (
            "a pair shown nine times and raised three days earlier went before a code task shown twice, "
            "or the old base before the pair"
        )

    async def test_a_person_s_request_still_goes_first_even_the_backlog(self, graph: Neo4jRepository) -> None:
        for name in ("changed", "older"):
            await _entry(graph, name)
        await _entry(graph, "newer", written="2026-09-30T06:00:00Z")
        now = datetime.now(UTC)
        await _code_task(graph, "changed", now - timedelta(hours=1))
        await _pair_task(graph, "newer", "older", now - timedelta(days=3))
        await _sweep(graph, _reads(changed=2, newer=9))
        await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/older"], requested_by="u", now=now,
        )

        assert await _taken_with_task(graph, now + timedelta(hours=2), runs=3) == [
            ("older", CODE), ("changed", CODE), ("newer", PAIR),
        ], "what a person asked for goes first, an unread backlog request or not; then the code task"

    async def test_control_with_no_code_task_waiting_the_pair_is_taken(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "older")
        await _entry(graph, "newer", written="2026-09-30T06:00:00Z")
        now = datetime.now(UTC)
        await _pair_task(graph, "newer", "older", now - timedelta(days=3))
        await _sweep(graph, _reads(newer=9))

        assert (await _taken_with_task(graph, now + timedelta(hours=2), runs=1)) == [("newer", PAIR)], (
            "pairs are not starved: with no code task in its class the pair goes ahead of the backlog"
        )
