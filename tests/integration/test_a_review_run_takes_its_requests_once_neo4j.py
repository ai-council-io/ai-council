"""The knowledge-review queue on a real Neo4j (ADR-195, KC-2.4, KC-2.19): a run takes due requests of
ONE line, nearest the oldest by the directory of their code, holds them until it answers or its
lease runs out, and records what the reviewer said under compare-and-set by run.

Requests are written by the sweep's own writer (`claim_reviews._raise`), so the lease reads the shape
the producer writes rather than one typed here.

WHAT TURNS THESE RED: the lease taking a request that is not due, or another line's; a held request
taken by a second run; an expired lease never freed; a module-mate passed over for a request in
another directory; an answer written by a run whose lease is gone; a failure retried forever, or an
absent worker counted as an attempt; a request for a deleted entry or a merged line handed to the
reviewer; a request about an entry review already set aside on its line handed out again before its
text changed (R-KR-49); the material missing what the task is given — the commit a code task's diff
runs from, the code and its place, a pair's other entry, the line's commit; the health read not
counting what waits and what went today by kind — code tasks, pairs, probes (KR-23).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import (
    set_branch_parent,
    set_overlay_watermark,
    upsert_branch,
)
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_review_queue import (
    CANDIDATES_PER_SLOT,
    LIMIT_LIFT_MARGIN,
    LIMIT_WAIT_CAP,
    MAX_ATTEMPTS,
    OUTCOME_ANSWERED,
    OUTCOME_COULD_NOT_REVIEW,
    OUTCOME_FAILED,
    OUTCOME_REFUSED,
    OUTCOME_UNREACHED,
    UNREACHED_WAIT,
    WAITING_FOR_RETRY,
    WAITING_FOR_WORKER,
    DueProject,
    Lease,
    ReviewComparison,
    ReviewOutcome,
    account_hold,
    due_claim_review_projects,
    knowledge_review_health,
    knowledge_review_queue,
    lease_claim_reviews,
    record_claim_review_outcomes,
    request_claim_reviews,
    spent_today,
)
from graph_service.domain.claim_review_queue import (
    HEALTH_WAITING_FOR_WORKER as WAITING_FOR_WORKER_STATE,
)
from graph_service.domain.claim_reviews import (
    CAUSE_BORROWED_NOT_A_CHANGE,
    CAUSE_DISMISSED,
    CAUSE_SAVE_IS_NOT_A_CHECK,
    CAUSE_TICKET_HISTORY,
    REASON_BORROWED,
    REASON_CODE_CHANGED,
    REASON_ENTRY_CHANGED,
    REASON_NEVER_CHECKED,
    REASON_OLD_BASE,
    REASON_SIMILAR_ENTRY,
    PairSpec,
    RequestSpec,
    _raise,
    raise_pair_reviews,
    request_fqn,
    sweep_claim_reviews,
)
from graph_service.domain.claims import (
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Supersession,
    apply_claim_delta,
    claim_fqn_for,
    code_check_on_line,
)
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "77777777-7777-7777-7777-777777777777"
REPO = "66666666-6666-6666-6666-666666666666"
MAIN = f"{PID}::branch/{REPO}/main"
FEAT = f"{PID}::branch/{REPO}/feat"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat"))
T0 = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)
LEASE = timedelta(minutes=30)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-05")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Lines ``main`` ← ``feat``; ``a/x.py`` holds ``f`` and ``g``, ``b/z.py`` holds ``h``."""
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
                tip_sha="c-main",
            )
            await upsert_branch(repo, project_id=PID, repo_id=REPO, name="feat", tip_sha="c-feat-tip")
            await set_branch_parent(repo, project_id=PID, repo_id=REPO, child="feat", parent="main")
            for path in ("ai-council/a/x.py", "ai-council/b/z.py"):
                await repo.upsert_node("File", f"{PID}::file/{path}", {
                    "project_id": PID, "path": path, "name": path.rsplit("/", 1)[-1],
                })
            await _function(repo, PID, "a.x.f", "ai-council/a/x.py", "fp-f", 10, 20)
            await _function(repo, PID, "a.x.g", "ai-council/a/x.py", "fp-g", 30, 40)
            await _function(repo, PID, "b.z.h", "ai-council/b/z.py", "fp-h", 5, 9)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _function(
    repo: Neo4jRepository, layer: str, dotted: str, path: str, fingerprint: str,
    start: int, end: int,
) -> None:
    await repo.upsert_node("Function", f"{layer}::python_function/{dotted}", {
        "project_id": layer, "name": dotted.rsplit(".", 1)[-1], "file_path": path,
        "ast_fingerprint": fingerprint, "start_line": start, "end_line": end,
    })


async def _entry(
    repo: Neo4jRepository, name: str, *, documents: tuple[str, ...] = (), body: str = "x",
    **props: Any,  # noqa: ANN401
) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": f"title of {name}", "type": "note",
        "content_hash": "h1", "content": body, **props,
    })
    for dotted in documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            k=fqn, f=f"{PID}::python_function/{dotted}",
        )
    return fqn


async def _request(
    repo: Neo4jRepository, entry: str, *, line: str = MAIN, raised: datetime = T0,
    not_before: datetime = T0, reasons: tuple[str, ...] = (REASON_CODE_CHANGED,),
) -> str:
    """One pending request, written by the sweep's own writer at the time it was raised."""
    spec = RequestSpec(
        entry_fqn=entry, line_fqn=line, incarnation="1", entry_hash="h1", code_signature="",
        reasons=reasons, not_before=not_before.isoformat(),
    )
    await _raise(repo, PID, [spec], raised.isoformat())
    return request_fqn(PID, spec)


async def _pair_request(
    repo: Neo4jRepository, entry: str, other: str, *, raised: datetime = T0, line: str = MAIN,
) -> str:
    """One pending pair task about ``entry`` and ``other``, written by the sweep's own writer."""
    spec = RequestSpec(
        entry_fqn=entry, line_fqn=line, incarnation="1", entry_hash="h1", code_signature="",
        reasons=(REASON_SIMILAR_ENTRY,), not_before=raised.isoformat(), task=KNOWLEDGE_REVIEW_TASK_PAIR,
        other_entry_fqn=other, other_entry_hash="h1",
    )
    await _raise(repo, PID, [spec], raised.isoformat())
    return request_fqn(PID, spec)


async def _probe(repo: Neo4jRepository, entry: str) -> str:
    fqn = f"{PID}::claim-review-probe/{entry.rsplit('/', 1)[-1]}"
    await repo.upsert_node("ClaimReviewProbe", fqn, {
        "project_id": PID, "entry_fqn": entry, "entry_hash": "h1", "task": "code", "kind": "code_holds",
        "line_fqn": MAIN, "incarnation": "1", "status": "pending", "reasons": ["calibration"],
        "not_before": T0.isoformat(), "raised_at": T0.isoformat(),
    })
    return fqn


async def _lease(
    repo: Neo4jRepository, *, run: str = "run-1", limit: int = 2, at: datetime | None = None,
    budget: int | None = None, daily: int | None = None,
    probes: bool = False,
) -> Lease:
    kwargs: dict[str, Any] = {} if budget is None else {"material_budget_chars": budget}
    return await lease_claim_reviews(
        repo, project_id=PID, run_id=run, limit=limit, lease_for=LEASE,
        now=at or T0 + timedelta(hours=1), daily_budget=daily,
        probes=probes, **kwargs,
    )


async def _status(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=fqn)
    return dict(rows[0]["r"])


def _names(lease: Lease) -> list[str]:
    return [item.entry_fqn.rsplit("/", 1)[-1] for item in lease.items]


class TestALeaseTakesOneLine:
    async def test_the_oldest_due_request_is_taken_with_its_module_mate(
        self, graph: Neo4jRepository,
    ) -> None:
        x = await _entry(graph, "x", documents=("a.x.f",))
        far = await _entry(graph, "far", documents=("b.z.h",))
        mate = await _entry(graph, "mate", documents=("a.x.g",))
        await _request(graph, x, raised=T0)
        await _request(graph, far, raised=T0 + timedelta(minutes=1))
        await _request(graph, mate, raised=T0 + timedelta(minutes=2))

        lease = await _lease(graph, limit=2)

        assert _names(lease) == ["x", "mate"], "the module-mate goes before an older request elsewhere"
        assert (lease.line_fqn, lease.branch, lease.repo_id) == (MAIN, "main", REPO)

    async def test_a_request_of_another_line_waits_for_a_run_of_its_own(
        self, graph: Neo4jRepository,
    ) -> None:
        x = await _entry(graph, "x", documents=("a.x.f",))
        on_feat = await _entry(graph, "on-feat", documents=("a.x.g",))
        await _request(graph, x, raised=T0)
        await _request(graph, on_feat, line=FEAT, raised=T0 + timedelta(minutes=1))

        lease = await _lease(graph, limit=5)

        assert _names(lease) == ["x"]

    async def test_a_request_inside_its_quiet_window_is_not_due(self, graph: Neo4jRepository) -> None:
        x = await _entry(graph, "x")
        await _request(graph, x, not_before=T0 + timedelta(hours=2))

        assert (await _lease(graph, at=T0 + timedelta(hours=1))).items == []
        assert _names(await _lease(graph, at=T0 + timedelta(hours=3))) == ["x"]

    async def test_a_held_request_is_taken_by_no_second_run_until_its_lease_runs_out(
        self, graph: Neo4jRepository,
    ) -> None:
        x = await _entry(graph, "x")
        fqn = await _request(graph, x)
        first = await _lease(graph, run="run-1", at=T0 + timedelta(hours=1))

        second = await _lease(graph, run="run-2", at=T0 + timedelta(hours=1, minutes=5))
        after = await _lease(graph, run="run-3", at=T0 + timedelta(hours=1) + LEASE + timedelta(seconds=1))

        assert (_names(first), second.items, _names(after)) == (["x"], [], ["x"])
        assert (await _status(graph, fqn))["lease_run"] == "run-3"

    async def test_a_run_that_asks_again_is_handed_what_it_already_holds(
        self, graph: Neo4jRepository,
    ) -> None:
        """The lease's answer can be lost on the way back and the activity retried under the same
        run: the run must get the requests it holds, not a second batch beside them."""
        for name in ("x", "y", "z", "w"):
            await _request(graph, await _entry(graph, name, documents=("a.x.f",)))

        first = await _lease(graph, run="run-1", limit=2)
        again = await _lease(graph, run="run-1", limit=2, at=T0 + timedelta(hours=1, seconds=5))

        assert _names(again) == _names(first)
        held = await graph.query(
            "MATCH (r:ClaimReviewRequest) WHERE r.lease_run = 'run-1' RETURN count(r) AS n",
        )
        assert held[0]["n"] == 2, "the retried lease took a second batch"

    async def test_a_run_retried_after_wait_cannot_lease_a_second_batch(self, graph: Neo4jRepository) -> None:
        for name in ("x", "y", "z"):
            await _request(graph, await _entry(graph, name))
        at = T0 + timedelta(hours=1)
        first, retry = await asyncio.gather(
            _lease(graph, run="same-run", limit=1, at=at, daily=2),
            _lease(graph, run="same-run", limit=1, at=at, daily=2),
        )
        [item] = first.items
        assert _names(retry) == _names(first)
        await record_claim_review_outcomes(
            graph, project_id=PID, run_id=first.run_id, now=at + timedelta(minutes=1),
            outcomes=[ReviewOutcome(request_fqn=item.request_fqn, kind=OUTCOME_UNREACHED)],
        )

        assert not (await _lease(graph, run="same-run", limit=2, at=at + LEASE, daily=2)).items
        assert len((await _lease(graph, run="new-run", limit=2, at=at + LEASE, daily=2)).items) == 2

    async def test_two_runs_with_one_request_issue_it_once(self, graph: Neo4jRepository) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        first, second = await asyncio.gather(
            _lease(graph, run="run-1"), _lease(graph, run="run-2"),
        )

        assert [item.request_fqn for item in first.items + second.items] == [fqn]
        issuer = first if first.items else second
        assert (await _status(graph, fqn))["lease_run"] == issuer.run_id

    async def test_two_runs_take_disjoint_batches_when_work_remains(self, graph: Neo4jRepository) -> None:
        for name in "abcdefgh":
            await _request(graph, await _entry(graph, name))

        first, second = await asyncio.gather(
            _lease(graph, run="run-1", limit=4), _lease(graph, run="run-2", limit=4),
        )

        assert len(first.items) == len(second.items) == 4
        assert not {i.request_fqn for i in first.items} & {i.request_fqn for i in second.items}

    async def test_the_material_budget_leaves_a_big_mate_for_the_next_run(
        self, graph: Neo4jRepository,
    ) -> None:
        x = await _entry(graph, "x", documents=("a.x.f",), body="a" * 100)
        big = await _entry(graph, "big", documents=("a.x.g",), body="b" * 1000)
        await _request(graph, x, raised=T0)
        await _request(graph, big, raised=T0 + timedelta(minutes=1))

        lease = await _lease(graph, limit=5, budget=500)

        assert _names(lease) == ["x"]

    async def test_a_seed_bigger_than_the_budget_still_goes_alone(self, graph: Neo4jRepository) -> None:
        """Otherwise it would block the queue forever; the reviewer says what it can do with it."""
        big = await _entry(graph, "big", body="b" * 1000)
        small = await _entry(graph, "small", body="s")
        await _request(graph, big, raised=T0)
        await _request(graph, small, raised=T0 + timedelta(minutes=1))

        lease = await _lease(graph, limit=5, budget=500)

        assert _names(lease) == ["big"]
        assert lease.items[0].content_chars == 1000


class TestWhatIsGoneIsNotReviewed:
    async def test_a_request_for_a_deleted_entry_is_closed_not_handed_out(
        self, graph: Neo4jRepository,
    ) -> None:
        gone = await _entry(graph, "gone", deleted_at="2026-10-01T06:30:00+00:00")
        live = await _entry(graph, "live")
        gone_request = await _request(graph, gone, raised=T0)
        await _request(graph, live, raised=T0 + timedelta(minutes=1))

        lease = await _lease(graph, limit=5)

        assert _names(lease) == ["live"]
        closed = await _status(graph, gone_request)
        assert closed["status"] == "obsolete" and "no longer" in closed["cause"]
        assert lease.closed == 1

    async def test_a_request_on_a_merged_line_is_closed(self, graph: Neo4jRepository) -> None:
        on_feat = await _entry(graph, "on-feat")
        fqn = await _request(graph, on_feat, line=FEAT)
        await graph.query("MATCH (b:Branch {fqn: $f}) SET b.status = 'merged'", f=FEAT)

        lease = await _lease(graph)

        assert lease.items == []
        assert (await _status(graph, fqn))["status"] == "obsolete"

    @pytest.mark.requirement("R-KR-46")
    async def test_a_request_for_ticket_history_is_closed_with_its_cause(
        self, graph: Neo4jRepository,
    ) -> None:
        """The sweep closes these within the hour; a run that reaches one first must not review it."""
        ticket = await _entry(graph, "ticket", provenance_source=SOURCE_DISTILL)
        live = await _entry(graph, "live")
        ticket_request = await _request(graph, ticket, raised=T0)
        await _request(graph, live, raised=T0 + timedelta(minutes=1))

        lease = await _lease(graph, limit=5)

        assert _names(lease) == ["live"]
        closed = await _status(graph, ticket_request)
        assert (closed["status"], closed["cause"]) == ("obsolete", CAUSE_TICKET_HISTORY)

    @pytest.mark.requirement("R-KR-01")
    async def test_a_request_raised_only_by_a_save_or_an_edit_is_closed_with_its_cause(
        self, graph: Neo4jRepository,
    ) -> None:
        """Neither a save (KC-2.17) nor an edit (KC-2.19) is a reason to check an entry against code."""
        saved, edited = await _entry(graph, "saved"), await _entry(graph, "edited")
        moved = await _entry(graph, "moved")
        saved_request = await _request(graph, saved, raised=T0, reasons=(REASON_NEVER_CHECKED,))
        edited_request = await _request(graph, edited, raised=T0, reasons=(REASON_ENTRY_CHANGED,))
        await _request(
            graph, moved, raised=T0 + timedelta(minutes=1),
            reasons=(REASON_ENTRY_CHANGED, REASON_CODE_CHANGED),
        )

        lease = await _lease(graph, limit=5)

        assert _names(lease) == ["moved"], "a request with a reason review still takes is reviewed"
        for fqn in (saved_request, edited_request):
            closed = await _status(graph, fqn)
            assert (closed["status"], closed["cause"]) == ("obsolete", CAUSE_SAVE_IS_NOT_A_CHECK)


@pytest.mark.requirement("R-KR-30")
async def test_a_branch_s_request_about_an_entry_no_review_checked_is_closed_not_handed_out(
    graph: Neo4jRepository,
) -> None:
    """Raised before the sweep stopped raising them (KC-2.20): the queue closes it itself, so no run
    spends a review on it while the next sweep is an hour away."""
    unchecked, checked = await _entry(graph, "unchecked"), await _entry(graph, "checked")
    await _marked(graph, checked)
    closed = await _request(graph, unchecked, line=FEAT, reasons=(REASON_BORROWED,))
    await _request(graph, checked, line=FEAT, raised=T0 + timedelta(minutes=1), reasons=(REASON_BORROWED,))
    await graph.query("MATCH (b:Branch {fqn: $b}) SET b.overlay_sha = 's1'", b=FEAT)

    lease = await _lease(graph, limit=5)

    assert _names(lease) == ["checked"], "control: an entry review checked on code is reviewed there"
    status = await _status(graph, closed)
    assert (status["status"], status["cause"]) == ("obsolete", CAUSE_BORROWED_NOT_A_CHANGE)


async def _marked(
    repo: Neo4jRepository, entry: str, *, outdated: bool = False, entry_hash: str = "h1",
) -> None:
    """Review's position for ``entry`` on main — outdated since c-main when ``outdated``."""
    applied = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read=entry_hash,
        content=ClaimContent(
            kind="code_description", check=CodeCheck(commit="c-main"),
            diverges_since="c-main" if outdated else "", divergence="w" if outdated else "",
            code_committed_at="2026-10-01T05:00:00+00:00", written_at="2026-09-29T00:00:00+00:00",
        ),
    )])
    assert not applied.refused, applied.refused


@pytest.mark.requirement("R-KR-49")
class TestWhatReviewSetAsideIsNotReviewedAgain:
    """An entry marked outdated, or replaced, on a line is not handed to the reviewer again there
    until its text changes — the queue closes what the sweep raised before the mark (R-KR-49)."""

    async def test_an_entry_marked_outdated_is_not_reviewed_again_on_its_line(
        self, graph: Neo4jRepository,
    ) -> None:
        outdated, holds = await _entry(graph, "outdated"), await _entry(graph, "holds")
        await _marked(graph, outdated, outdated=True)
        await _marked(graph, holds)
        dismissed = await _request(graph, outdated, raised=T0)
        await _request(graph, holds, raised=T0 + timedelta(minutes=1))

        lease = await _lease(graph, limit=5)

        assert _names(lease) == ["holds"], "an entry that holds is reviewed when its code moves"
        closed = await _status(graph, dismissed)
        assert (closed["status"], closed["cause"]) == ("obsolete", CAUSE_DISMISSED)

    async def test_an_entry_replaced_on_its_line_is_not_asked_about_again(
        self, graph: Neo4jRepository,
    ) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        await _marked(graph, old)
        applied = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=new, entry_hash_read="h1",
            content=ClaimContent(kind="", check=CodeCheck(commit="")),
            supersedes=(Supersession(claim_fqn_for(PID, old, MAIN, "1"), "c-main"),),
        )])
        assert not applied.refused, applied.refused
        dismissed = await _request(graph, old, raised=T0)

        lease = await _lease(graph, limit=5)

        assert lease.items == []
        assert (await _status(graph, dismissed))["cause"] == CAUSE_DISMISSED

    async def test_an_edit_of_the_text_makes_it_reviewable_again(self, graph: Neo4jRepository) -> None:
        """The control: the same mark over another text is about what the entry no longer says."""
        outdated = await _entry(graph, "outdated")
        await _marked(graph, outdated, outdated=True)
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h2'", k=outdated)
        await _request(graph, outdated, raised=T0)

        assert _names(await _lease(graph, limit=5)) == ["outdated"]

    async def test_a_pair_about_a_replaced_entry_is_not_asked_again(self, graph: Neo4jRepository) -> None:
        old, new, newest = [await _entry(graph, n) for n in ("old", "new", "newest")]
        await _marked(graph, old)
        await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=new, entry_hash_read="h1",
            content=ClaimContent(kind="", check=CodeCheck(commit="")),
            supersedes=(Supersession(claim_fqn_for(PID, old, MAIN, "1"), "c-main"),),
        )])
        await raise_pair_reviews(
            graph, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=T0,
            pairs=[PairSpec(entry_fqn=newest, entry_hash="h1", other_entry_fqn=old, other_entry_hash="h1")],
        )

        lease = await _lease(graph, limit=5)

        assert lease.items == [], "the other entry of the pair was already replaced on this line"


class TestTheMaterial:
    async def test_a_code_task_is_given_the_commit_its_diff_runs_from_and_the_code_that_moved(
        self, graph: Neo4jRepository,
    ) -> None:
        x = await _entry(graph, "x", documents=("a.x.f",), body="body of x", affected_patterns='["a/x.py"]')
        # Another entry on the same code: a code task is about ITS entry, and is told of no other.
        neighbour = await _entry(graph, "neighbour", documents=("a.x.f",))
        await anchor_entry(graph, project_id=PID, entry_fqn=neighbour,
                           anchors=[BranchAnchor(REPO, "main", "c-main")])
        check = await code_check_on_line(
            graph, project_id=PID, repo_id=REPO, branch="main", commit="c-old", text="`f` adds one",
        )
        # A position a review checked whole: only over such a position is a change asked with its diff
        # (KC-2.35) — over any other the task is the whole entry, tested in
        # `test_a_first_check_reads_the_entry_whole_neo4j.py`.
        applied = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=x, entry_hash_read="h1",
            content=ClaimContent(kind="code_description", check=check, checked_whole=True),
        )])
        assert not applied.refused
        await graph.query(
            "MATCH (f:Function {fqn: $f}) SET f.ast_fingerprint = 'fp-f2'",
            f=f"{PID}::python_function/a.x.f",
        )
        await _request(graph, x)

        [item] = (await _lease(graph)).items

        assert (item.task, item.entry_title, item.entry_type, item.content_chars) == (
            "code", "title of x", "note", 9,
        )
        assert item.reasons == (REASON_CODE_CHANGED,)
        assert item.from_commit == "c-old", "the diff runs from the commit the position was checked on"
        [symbol] = item.symbols
        assert (symbol.identity, symbol.name, symbol.kind, symbol.file_path) == (
            "python_function/a.x.f", "f", "Function", "ai-council/a/x.py",
        )
        assert (symbol.start_line, symbol.end_line) == (10, 20)
        assert (symbol.fingerprint_now, symbol.fingerprint_checked) == ("fp-f2", "fp-f")
        assert item.affected_patterns == ("a/x.py",)
        assert item.other_entry_fqn == "", "a code task names no other entry"

    async def test_a_pair_task_is_given_its_other_entry_as_it_is_now(self, graph: Neo4jRepository) -> None:
        old = await _entry(graph, "old", body="the budget is 2 000", documents=("a.x.f",))
        new = await _entry(graph, "new", body="the budget is 8 000")
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h-old-now'", k=old)
        await raise_pair_reviews(
            graph, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=T0,
            pairs=[PairSpec(entry_fqn=new, entry_hash="h1", other_entry_fqn=old, other_entry_hash="h-old-now")],
        )

        [item] = (await _lease(graph)).items

        assert (item.task, item.entry_fqn, item.other_entry_fqn) == ("pair", new, old)
        assert (item.other_entry_title, item.other_entry_type, item.other_entry_hash) == (
            "title of old", "note", "h-old-now",
        )
        assert item.other_content_chars == len("the budget is 2 000")
        assert (item.symbols, item.from_commit) == ((), ""), "a pair task reads no code"

    async def test_a_pair_whose_other_entry_is_gone_is_closed(self, graph: Neo4jRepository) -> None:
        old = await _entry(graph, "old", deleted_at="2026-10-01T06:30:00+00:00")
        new = await _entry(graph, "new")
        await raise_pair_reviews(
            graph, project_id=PID, line={"fqn": MAIN, "incarnation": "1"}, now=T0,
            pairs=[PairSpec(entry_fqn=new, entry_hash="h1", other_entry_fqn=old, other_entry_hash="h1")],
        )

        lease = await _lease(graph)

        assert (lease.items, lease.closed) == ([], 1)

    async def test_an_entry_never_checked_names_its_bound_code_without_a_checked_fingerprint(
        self, graph: Neo4jRepository,
    ) -> None:
        x = await _entry(graph, "x", documents=("b.z.h",))
        await _request(graph, x)

        [item] = (await _lease(graph)).items

        assert item.from_commit == "", "no position names a commit: there is no diff, only the code"
        [symbol] = item.symbols
        assert (symbol.identity, symbol.fingerprint_now, symbol.fingerprint_checked) == (
            "python_function/b.z.h", "fp-h", "",
        )

    async def test_a_line_with_an_overlay_is_checked_out_at_the_overlay_s_commit(
        self, graph: Neo4jRepository,
    ) -> None:
        on_feat = await _entry(graph, "on-feat")
        await _request(graph, on_feat, line=FEAT)
        await set_overlay_watermark(
            graph, project_id=PID, repo_id=REPO, name="feat", sha="c-feat-overlay",
            base_sha="c-main", base_branch="main",
        )

        lease = await _lease(graph)

        assert (lease.branch, lease.checkout_sha) == ("feat", "c-feat-overlay")

    async def test_the_base_line_is_checked_out_at_its_tip(self, graph: Neo4jRepository) -> None:
        await _request(graph, await _entry(graph, "x"))

        assert (await _lease(graph)).checkout_sha == "c-main"

    async def test_the_symbol_a_branch_changed_is_read_from_its_overlay(
        self, graph: Neo4jRepository,
    ) -> None:
        on_feat = await _entry(graph, "on-feat", documents=("a.x.f",))
        await set_overlay_watermark(
            graph, project_id=PID, repo_id=REPO, name="feat", sha="c-feat-overlay",
            base_sha="c-main", base_branch="main",
        )
        await graph.upsert_node("File", f"{FEAT_OVERLAY}::file/ai-council/a/x.py", {
            "project_id": FEAT_OVERLAY, "path": "ai-council/a/x.py", "name": "x.py",
        })
        await _function(graph, FEAT_OVERLAY, "a.x.f", "ai-council/a/x.py", "fp-feat", 12, 25)
        await _request(graph, on_feat, line=FEAT)

        [item] = (await _lease(graph)).items

        [symbol] = item.symbols
        assert (symbol.fingerprint_now, symbol.start_line, symbol.end_line) == ("fp-feat", 12, 25)


class TestOutcomes:
    async def _leased(self, graph: Neo4jRepository, name: str = "x") -> str:
        fqn = await _request(graph, await _entry(graph, name))
        await _lease(graph, run="run-1")
        return fqn

    async def test_an_answer_is_kept_as_a_proposal_and_the_same_state_is_not_raised_again(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await self._leased(graph)
        answer = json.dumps({"entry_fqn": "x", "outcome": "reviewed"})

        report = await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(
                request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json=answer, model="m",
                answered_by=("m-real",), reviewed_hash="h-read", diff_shown=True, tier="short",
                evidence_kind="cut",
            ),
        ], now=T0 + timedelta(hours=1, minutes=10))

        stored = await _status(graph, fqn)
        assert report.answered == 1
        assert (stored["status"], stored["answer"], stored["model"], list(stored["answered_by"])) == (
            "answered", answer, "m", ["m-real"],
        )
        assert stored["run_id"] == "run-1" and "lease_until" not in stored
        # The body the verdict is about — what applying it later compares against (KC-2.7).
        assert stored["reviewed_hash"] == "h-read"
        # What the reviewer was given, and why (KR-15): the reason a diff is missing or shortened is
        # a fact about the answer, written with it.
        assert (stored["diff_shown"], stored["tier"], stored["evidence_kind"]) == (True, "short", "cut")

    @pytest.mark.requirement("R-KR-41")
    async def test_a_refusal_is_named_and_closes_the_state(self, graph: Neo4jRepository) -> None:
        fqn = await self._leased(graph)

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(
                request_fqn=fqn, kind=OUTCOME_REFUSED, cause="the model declined",
                # Handed an answer anyway: a refusal keeps none, so there is nothing to apply.
                answer_json=json.dumps({"entry_fqn": "x", "outcome": "reviewed"}),
            ),
        ])

        stored = await _status(graph, fqn)
        assert (stored["status"], stored["cause"]) == ("refused", "the model declined")
        assert "answer" not in stored
        assert (await _lease(graph, run="run-2", at=T0 + timedelta(days=1))).items == []

    async def test_could_not_review_is_its_own_closed_state_with_its_reason(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await self._leased(graph)

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(
                request_fqn=fqn, kind=OUTCOME_COULD_NOT_REVIEW, cause="code not in tree",
                reviewed_hash="h-read",
            ),
        ])

        stored = await _status(graph, fqn)
        assert (stored["status"], stored["reviewed_hash"]) == ("could_not_review", "h-read")

    async def test_an_answer_from_a_run_that_lost_its_lease_is_not_written(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await self._leased(graph)
        await _lease(graph, run="run-2", at=T0 + timedelta(hours=1) + LEASE + timedelta(seconds=1))

        report = await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json="{}"),
        ])

        assert report.lost == (fqn,)
        stored = await _status(graph, fqn)
        assert (stored["status"], stored["lease_run"]) == ("leased", "run-2")

    async def test_a_failure_waits_and_is_retried_until_the_attempts_run_out(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        at = T0 + timedelta(hours=1)
        stored: dict[str, Any] = {}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            lease = await _lease(graph, run=f"run-{attempt}", at=at)
            assert _names(lease) == ["x"], f"attempt {attempt} was not handed out"
            await record_claim_review_outcomes(graph, project_id=PID, run_id=f"run-{attempt}", outcomes=[
                ReviewOutcome(request_fqn=fqn, kind=OUTCOME_FAILED, cause=f"crash {attempt}"),
            ], now=at)
            stored = await _status(graph, fqn)
            assert stored["attempts"] == attempt
            assert (await _lease(graph, run="early", at=at + timedelta(seconds=1))).items == []
            at += timedelta(days=1)

        assert (stored["status"], stored["cause"]) == ("failed", f"crash {MAX_ATTEMPTS}")
        assert (await _lease(graph, run="after", at=at)).items == []

    @pytest.mark.requirement("R-KR-36")
    async def test_an_absent_worker_costs_no_attempt(self, graph: Neo4jRepository) -> None:
        fqn = await self._leased(graph)

        report = await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=fqn, kind=OUTCOME_UNREACHED, cause="no worker polls"),
        ], now=T0 + timedelta(hours=1))

        stored = await _status(graph, fqn)
        assert report.waiting == 1
        assert (stored["status"], int(stored.get("attempts") or 0), stored["cause"]) == (
            "pending", 0, "no worker polls",
        )
        assert stored["not_before"] > (T0 + timedelta(hours=1)).isoformat()

    @pytest.mark.requirement("R-KR-36")
    async def test_an_account_at_its_limit_holds_the_request_until_the_limit_lifts(
        self, graph: Neo4jRepository,
    ) -> None:
        """2026-10-13: a weekly limit held the host's account for hours and every request it
        stopped came due again every fifteen minutes — a lease, a checkout and a refused run each
        time. The moment the client named holds the request; a minute past it, it is due."""
        fqn = await self._leased(graph)
        now = T0 + timedelta(hours=1)
        lifts = now + timedelta(hours=20)

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=fqn, kind=OUTCOME_UNREACHED, cause="at its limit",
                          resume_at=lifts.isoformat()),
        ], now=now)

        stored = await _status(graph, fqn)
        assert (stored["status"], int(stored.get("attempts") or 0)) == ("pending", 0)
        assert datetime.fromisoformat(stored["not_before"]) == lifts + LIMIT_LIFT_MARGIN
        assert (await _lease(graph, run="early", at=lifts)).items == []
        due = await _lease(graph, run="after", at=lifts + LIMIT_LIFT_MARGIN + timedelta(seconds=1))
        assert _names(due) == ["x"]

    @pytest.mark.requirement("R-KR-36")
    @pytest.mark.parametrize(("named", "held_for"), [
        pytest.param(timedelta(minutes=-30), UNREACHED_WAIT, id="a-reset-already-past"),
        pytest.param(timedelta(minutes=3), UNREACHED_WAIT, id="a-reset-sooner-than-the-own-wait"),
        pytest.param(timedelta(days=30), LIMIT_WAIT_CAP, id="a-reset-past-the-longest-window"),
        pytest.param(None, UNREACHED_WAIT, id="a-reset-that-is-no-moment"),
    ])
    async def test_a_named_reset_holds_within_the_queue_s_bounds(
        self, graph: Neo4jRepository, named: timedelta | None, held_for: timedelta,
    ) -> None:
        """Never shorter than the queue's own wait, never past the client's longest window
        (seven days) — a wrong clock on either side must not park a request for a month."""
        fqn = await self._leased(graph)
        now = T0 + timedelta(hours=1)
        resume_at = "2pm (Europe/Volgograd)" if named is None else (now + named).isoformat()

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=fqn, kind=OUTCOME_UNREACHED, cause="at its limit",
                          resume_at=resume_at),
        ], now=now)

        stored = await _status(graph, fqn)
        assert datetime.fromisoformat(stored["not_before"]) == now + held_for


class TestAnAccountAtItsLimitHoldsTheWholeQueue:
    """2026-10-13 18:30 local: the host's account met its session limit, and the dispatch went on
    starting runs every two minutes — each a lease, a checkout and a refusal in 0.6 s, parking
    requests that never needed touching. The account is one for every project, so one run that met
    it speaks for the whole queue."""

    async def _limited(self, graph: Neo4jRepository, *, now: datetime, lifts: str) -> str:
        fqn = await _request(graph, await _entry(graph, "x"))
        await _lease(graph, run="run-1", at=now)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=fqn, kind=OUTCOME_UNREACHED, cause="at its limit until 7pm",
                          resume_at=lifts),
        ], now=now)
        return fqn

    async def test_the_named_lift_holds_every_project_and_lets_go_a_minute_past_it(
        self, graph: Neo4jRepository,
    ) -> None:
        now = T0 + timedelta(hours=1)
        lifts = now + timedelta(hours=2)
        await self._limited(graph, now=now, lifts=lifts.isoformat())

        hold = await account_hold(graph, now=now + timedelta(minutes=1))
        assert hold is not None
        assert (datetime.fromisoformat(hold.until), hold.cause) == (
            lifts + LIMIT_LIFT_MARGIN, "at its limit until 7pm",
        )
        assert await account_hold(graph, now=lifts + LIMIT_LIFT_MARGIN + timedelta(seconds=1)) is None

    async def test_an_answer_after_the_limit_lifts_the_hold_before_its_moment(
        self, graph: Neo4jRepository,
    ) -> None:
        """An answer proves the account works again — a limit lifted early, or one that held one
        model only: the queue does not sit out a moment the account no longer keeps."""
        now = T0 + timedelta(hours=1)
        answered = await _request(graph, await _entry(graph, "y"))
        in_flight = await _lease(graph, run="run-2", at=now)
        assert [item.request_fqn for item in in_flight.items] == [answered]
        await self._limited(graph, now=now, lifts=(now + timedelta(hours=2)).isoformat())
        later = now + timedelta(minutes=5)

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-2", outcomes=[
            ReviewOutcome(request_fqn=answered, kind=OUTCOME_ANSWERED, answer_json="{}"),
        ], now=later)

        assert await account_hold(graph, now=later + timedelta(seconds=1)) is None

    async def test_a_limit_that_named_no_moment_holds_nothing_but_its_requests(
        self, graph: Neo4jRepository,
    ) -> None:
        now = T0 + timedelta(hours=1)
        await self._limited(graph, now=now, lifts="")

        assert await account_hold(graph, now=now + timedelta(minutes=1)) is None

    async def test_a_calibration_run_that_met_the_limit_holds_the_queue_too(
        self, graph: Neo4jRepository,
    ) -> None:
        """The probes run under the same account; the fact is the account's, so it is kept even
        when the run no longer held what it reported on."""
        now = T0 + timedelta(hours=1)
        lifts = now + timedelta(hours=3)

        report = await record_claim_review_outcomes(graph, project_id=PID, run_id="cal-1", outcomes=[
            ReviewOutcome(request_fqn=f"{PID}::claim-review-probe/gone", kind=OUTCOME_UNREACHED,
                          cause="at its limit", resume_at=lifts.isoformat()),
        ], now=now, probes=True)

        assert report.lost == (f"{PID}::claim-review-probe/gone",)
        hold = await account_hold(graph, now=now)
        assert hold is not None and datetime.fromisoformat(hold.until) == lifts + LIMIT_LIFT_MARGIN

    async def test_the_health_names_the_hold_on_every_project_that_waits(
        self, graph: Neo4jRepository,
    ) -> None:
        now = T0 + timedelta(hours=1)
        lifts = now + timedelta(hours=2)
        await self._limited(graph, now=now, lifts=lifts.isoformat())
        untouched = await _request(graph, await _entry(graph, "untouched"))
        blocked = await _lease(graph, run="already-dispatched", daily=10, at=now + timedelta(minutes=1))
        assert not blocked.items
        assert (await _status(graph, untouched)).get("taken_at") is None

        [health] = await knowledge_review_health(graph, now=now + timedelta(minutes=1))

        assert health.state == WAITING_FOR_WORKER_STATE
        assert "at its limit until 7pm" in health.state_reason
        assert (lifts + LIMIT_LIFT_MARGIN).isoformat() in health.state_reason


OTHER = "88888888-8888-8888-8888-888888888888"


class TestTheAnswerSaysWhatItWasCheckedAt:
    """KC-2.6: a verdict about code is a verdict about one commit, and a hiding one about passes."""

    async def test_the_lease_says_when_the_commit_it_checks_out_was_made(
        self, graph: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph, project_id=PID, repo_id=REPO, name="main", tip_sha="c-main",
            tip_committed_at="2026-09-29T17:00:36Z",
        )
        await _request(graph, await _entry(graph, "x"))

        lease = await _lease(graph)

        assert (lease.checkout_sha, lease.checkout_committed_at) == (
            "c-main", "2026-09-29T17:00:36Z",
        )

    async def test_an_overlay_commit_other_than_the_tip_has_no_known_time(
        self, graph: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph, project_id=PID, repo_id=REPO, name="feat", tip_sha="c-feat-tip",
            tip_committed_at="2026-10-01T08:00:00Z",
        )
        await set_overlay_watermark(
            graph, project_id=PID, repo_id=REPO, name="feat", sha="c-feat-overlay",
            base_sha="c-main", base_branch="main",
        )
        await _request(graph, await _entry(graph, "on-feat"), line=FEAT)

        lease = await _lease(graph)

        # The tip's time is not the overlay commit's: unknown, so no divergence there hides.
        assert (lease.checkout_sha, lease.checkout_committed_at) == ("c-feat-overlay", "")

    async def test_an_overlay_at_the_tip_carries_the_tip_s_time(self, graph: Neo4jRepository) -> None:
        await upsert_branch(
            graph, project_id=PID, repo_id=REPO, name="feat", tip_sha="c-feat-tip",
            tip_committed_at="2026-10-01T08:00:00Z",
        )
        await set_overlay_watermark(
            graph, project_id=PID, repo_id=REPO, name="feat", sha="c-feat-tip",
            base_sha="c-main", base_branch="main",
        )
        await _request(graph, await _entry(graph, "on-feat"), line=FEAT)

        lease = await _lease(graph)

        assert (lease.checkout_sha, lease.checkout_committed_at) == (
            "c-feat-tip", "2026-10-01T08:00:00Z",
        )

    async def test_an_answer_keeps_its_commit_its_passes_and_who_confirmed_it(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        await _lease(graph, run="run-1")

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(
                request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json="{}", model="m",
                answered_by=("claude-sonnet-5",), reviewed_hash="h-read", checked_sha="c-main",
                checked_committed_at="2026-09-29T17:00:36Z", passes=2,
                confirmed_by=("claude-opus-5-5",),
            ),
        ], now=T0 + timedelta(hours=1, minutes=10))

        stored = await _status(graph, fqn)
        assert (stored["checked_sha"], stored["checked_committed_at"], stored["passes"]) == (
            "c-main", "2026-09-29T17:00:36Z", 2,
        )
        assert list(stored["confirmed_by"]) == ["claude-opus-5-5"]

    async def test_a_comparison_is_kept_whatever_its_request_became(
        self, graph: Neo4jRepository,
    ) -> None:
        agreed = await _request(graph, await _entry(graph, "agreed"))
        disputed = await _request(graph, await _entry(graph, "disputed"))
        alone = await _request(graph, await _entry(graph, "alone"))
        await _lease(graph, run="run-1", limit=3)
        compared = {
            "first_by": ("claude-sonnet-5",), "second_by": ("claude-opus-5-5",),
            "first_actions": ("duplicate knowledge/note/c",),
        }

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(
                request_fqn=agreed, kind=OUTCOME_ANSWERED, answer_json="{}", passes=2,
                comparison=ReviewComparison(
                    **compared, second_actions=("duplicate knowledge/note/c",), agreed=True,
                ),
            ),
            # The passes disagreed and no third settled it: the request goes back to the queue,
            # and the disagreement still counts.
            ReviewOutcome(
                request_fqn=disputed, kind=OUTCOME_FAILED, cause="three passes disagreed",
                comparison=ReviewComparison(**compared, second_actions=(), agreed=False),
            ),
            ReviewOutcome(request_fqn=alone, kind=OUTCOME_ANSWERED, answer_json="{}", passes=1),
        ], now=T0 + timedelta(hours=1, minutes=10))

        rows = await graph.query(
            "MATCH (r:ClaimReviewRequest)-[:COMPARED]->(c:ClaimReviewComparison) "
            "RETURN r.fqn AS request, c.agreed AS agreed, c.project_id AS pid, c.at AS at, "
            "c.first_by AS first_by, c.second_by AS second_by, c.second_actions AS second "
            "ORDER BY request",
        )
        assert [(r["request"], r["agreed"], list(r["second"])) for r in rows] == sorted([
            (agreed, True, ["duplicate knowledge/note/c"]), (disputed, False, []),
        ])
        assert {r["pid"] for r in rows} == {PID}
        assert {r["at"] for r in rows} == {(T0 + timedelta(hours=1, minutes=10)).isoformat()}
        assert {tuple(r["first_by"]) + tuple(r["second_by"]) for r in rows} == {
            ("claude-sonnet-5", "claude-opus-5-5"),
        }

    @pytest.mark.requirement("R-KR-19")
    async def test_the_panel_counts_each_project_s_comparisons_of_the_week(
        self, graph: Neo4jRepository,
    ) -> None:
        now = T0 + timedelta(days=8)
        for name, at, agreed in (
            ("old", T0, True),                                   # outside the week
            ("agreed", now - timedelta(days=1), True),
            ("disputed", now - timedelta(hours=2), False),
            ("legacy", now - timedelta(hours=1), "True"),        # a boolean spelled as text
        ):
            await graph.query(
                "CREATE (:ClaimReviewComparison {fqn: $fqn, project_id: $pid, at: $at, agreed: $agreed})",
                fqn=f"{PID}::claim-review-comparison/run/{name}", pid=PID, at=at.isoformat(),
                agreed=agreed,
            )

        [health] = await knowledge_review_health(graph, now=now)

        assert (health.compared, health.agreed) == (3, 2)

    async def test_a_comparison_from_a_run_that_lost_its_lease_is_not_kept(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        await _lease(graph, run="run-1")

        report = await record_claim_review_outcomes(graph, project_id=PID, run_id="run-2", outcomes=[
            ReviewOutcome(
                request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json="{}", passes=2,
                comparison=ReviewComparison(
                    first_by=("a",), second_by=("b",), first_actions=("x",), second_actions=("x",),
                    agreed=True,
                ),
            ),
        ], now=T0 + timedelta(hours=1, minutes=10))

        assert report.lost == (fqn,)
        assert await graph.query("MATCH (c:ClaimReviewComparison) RETURN c") == []


class TestARecordIndexesWhatItWrites:
    """KR-28: the label of a comparison is named to the record's transaction, so the write path puts
    ``idx_fqn_claimreviewcomparison`` in place like every other type's — on a fresh store, before the
    transaction opens, on the request branch and on the probe branch. The dropped index stands for a
    store that never had it; ``_indexed_labels`` starts empty with each test's repository."""

    COMPARISON_INDEX = "idx_fqn_claimreviewcomparison"

    async def _online_indexes(self, repo: Neo4jRepository) -> set[str]:
        await repo.query("CALL db.awaitIndexes(300)")
        rows = await repo.query("SHOW INDEXES YIELD name, state RETURN name, state")
        return {str(r["name"]) for r in rows if r["state"] == "ONLINE"}

    async def test_a_record_with_a_comparison_leaves_the_comparison_s_index(
        self, graph: Neo4jRepository,
    ) -> None:
        await graph.query(f"DROP INDEX {self.COMPARISON_INDEX} IF EXISTS")
        assert self.COMPARISON_INDEX not in await self._online_indexes(graph)
        compared = await _request(graph, await _entry(graph, "compared"))
        await _lease(graph, run="run-1", limit=1)

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(
                request_fqn=compared, kind=OUTCOME_ANSWERED, answer_json="{}", passes=2,
                comparison=ReviewComparison(
                    first_by=("a",), second_by=("b",), first_actions=("x",), second_actions=("x",),
                    agreed=True,
                ),
            ),
        ], now=T0 + timedelta(hours=1))

        assert await graph.query("MATCH (c:ClaimReviewComparison) RETURN c.fqn AS fqn")
        indexes = await self._online_indexes(graph)
        assert self.COMPARISON_INDEX in indexes
        # The control: the same listing holds the index the same path has always put in place.
        assert "idx_fqn_claimreviewrequest" in indexes

    async def test_the_probe_branch_of_the_record_declares_it_too(self, graph: Neo4jRepository) -> None:
        await graph.query(f"DROP INDEX {self.COMPARISON_INDEX} IF EXISTS")

        await record_claim_review_outcomes(
            graph, project_id=PID, run_id="run-1", outcomes=[], probes=True, now=T0 + timedelta(hours=1),
        )

        indexes = await self._online_indexes(graph)
        assert self.COMPARISON_INDEX in indexes
        assert "idx_fqn_claimreviewprobe" in indexes


async def _request_in(project: str, repo: Neo4jRepository, name: str, *, raised: datetime) -> str:
    """A pending request of another project, by the same writer — the queue is read across projects."""
    spec = RequestSpec(
        entry_fqn=f"{project}::knowledge/note/{name}", line_fqn=f"{project}::branch/{REPO}/main",
        incarnation="1", entry_hash="h1", code_signature="", reasons=(REASON_CODE_CHANGED,),
        not_before=raised.isoformat(),
    )
    await _raise(repo, project, [spec], raised.isoformat())
    return request_fqn(project, spec)


class TestWhichProjectsHaveWork:
    """The dispatch asks once which projects hold due requests, so a quiet project costs no run."""

    async def test_the_projects_with_due_requests_are_named_oldest_first(
        self, graph: Neo4jRepository,
    ) -> None:
        await _request_in(OTHER, graph, "o1", raised=T0)
        await _request(graph, await _entry(graph, "x"), raised=T0 + timedelta(minutes=5))
        await _request(graph, await _entry(graph, "y"), raised=T0 + timedelta(minutes=6))

        due = await due_claim_review_projects(graph, limit=10, now=T0 + timedelta(hours=1))

        assert due == [
            DueProject(project_id=OTHER, due=1, oldest_raised_at=T0.isoformat()),
            DueProject(
                project_id=PID, due=2, oldest_raised_at=(T0 + timedelta(minutes=5)).isoformat(),
            ),
        ]

    async def test_what_is_not_due_names_no_project(self, graph: Neo4jRepository) -> None:
        quiet = await _entry(graph, "quiet")
        await _request(graph, quiet, not_before=T0 + timedelta(hours=5))
        answered = await _request(graph, await _entry(graph, "answered"))
        await _lease(graph, run="run-1", limit=1)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=answered, kind=OUTCOME_ANSWERED, answer_json="{}"),
        ])

        assert await due_claim_review_projects(graph, limit=10, now=T0 + timedelta(hours=1)) == []

    async def test_a_lease_that_ran_out_makes_its_project_due_again(
        self, graph: Neo4jRepository,
    ) -> None:
        await _request(graph, await _entry(graph, "x"))
        await _lease(graph, run="run-1", at=T0 + timedelta(hours=1))
        during = T0 + timedelta(hours=1) + LEASE - timedelta(seconds=1)
        after = T0 + timedelta(hours=1) + LEASE + timedelta(seconds=1)

        assert await due_claim_review_projects(graph, limit=10, now=during) == []
        assert [d.project_id for d in await due_claim_review_projects(graph, limit=10, now=after)] == [
            PID,
        ]

    async def test_the_answer_stops_at_its_limit_oldest_first(self, graph: Neo4jRepository) -> None:
        await _request_in(OTHER, graph, "o1", raised=T0 + timedelta(minutes=1))
        await _request(graph, await _entry(graph, "x"), raised=T0)

        due = await due_claim_review_projects(graph, limit=1, now=T0 + timedelta(hours=1))

        assert [d.project_id for d in due] == [PID]


@pytest.mark.requirement("R-KR-53")
class TestTheOldestChangeGoesFirst:
    """The queue is taken oldest change first (KC-2.21): there is no deadline to rank by, and a
    project's daily budget decides how much of it a day takes (R-KR-53).

    The change is what counts, not when the sweep raised the request: a request raised late about
    an old change is still old.
    """

    NOW = T0 + timedelta(hours=6)

    async def test_the_oldest_change_is_leased_before_a_fresh_one(
        self, graph: Neo4jRepository,
    ) -> None:
        # More old requests than one slot's window of candidates, and a fresh change after them.
        for i in range(CANDIDATES_PER_SLOT + 1):
            await _request(graph, await _entry(graph, f"old{i}"), raised=T0 + timedelta(minutes=i))
        await _request(graph, await _entry(graph, "fresh"), raised=self.NOW - timedelta(minutes=20))

        lease = await _lease(graph, limit=1, at=self.NOW)

        assert _names(lease) == ["old0"]

    async def test_the_line_of_the_oldest_change_is_the_one_taken(
        self, graph: Neo4jRepository,
    ) -> None:
        await _request(graph, await _entry(graph, "on-feat"), line=FEAT, raised=T0)
        for i in range(3):
            await _request(graph, await _entry(graph, f"main{i}"), raised=T0 + timedelta(minutes=5 + i))

        lease = await _lease(graph, limit=2, at=self.NOW)

        assert (lease.line_fqn, _names(lease)) == (FEAT, ["on-feat"])

    async def test_the_change_is_what_counts_not_when_the_sweep_raised_it(
        self, graph: Neo4jRepository,
    ) -> None:
        # Raised last, but about a change made hours before (the entry was edited at T0): it is the
        # oldest change, so it goes first.
        old_change = RequestSpec(
            entry_fqn=await _entry(graph, "old-change"), line_fqn=MAIN, incarnation="1",
            entry_hash="h1", code_signature="", reasons=(REASON_CODE_CHANGED,),
            not_before=T0.isoformat(), event_at=T0.isoformat(),
        )
        await _request(graph, await _entry(graph, "new-change"), raised=self.NOW - timedelta(minutes=50))
        await _raise(graph, PID, [old_change], (self.NOW - timedelta(minutes=10)).isoformat())

        lease = await _lease(graph, limit=1, at=self.NOW)

        assert _names(lease) == ["old-change"]

    async def test_the_project_with_the_oldest_change_is_named_first(
        self, graph: Neo4jRepository,
    ) -> None:
        await _request_in(OTHER, graph, "old", raised=T0)
        await _request(graph, await _entry(graph, "x"), raised=self.NOW - timedelta(minutes=10))

        due = await due_claim_review_projects(graph, limit=1, now=self.NOW)

        assert [d.project_id for d in due] == [OTHER]


async def test_an_answered_state_is_not_raised_again_by_the_sweep(graph: Neo4jRepository) -> None:
    """The proposal keeps its state's key: the hourly sweep finds the same state already requested."""
    await graph.query(
        "MERGE (s:KnowledgeReviewState {fqn: $f}) SET s.project_id = $pid, s.enabled_at = $at",
        f=f"{PID}::knowledge-review-state", pid=PID, at="2026-01-01T00:00:00+00:00",
    )
    # A position checked on this line, then its code moved: the sweep raises "code changed".
    x = await _entry(graph, "x", documents=("a.x.f",))
    check = await code_check_on_line(
        graph, project_id=PID, repo_id=REPO, branch="main", commit="c-main", text="`f` holds",
    )
    applied = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=x, entry_hash_read="h1",
        content=ClaimContent(kind="code_description", check=check),
    )])
    assert not applied.refused
    await graph.query(
        "MATCH (f:Function {fqn: $f}) SET f.ast_fingerprint = 'fp-f2'", f=f"{PID}::python_function/a.x.f",
    )
    first = await sweep_claim_reviews(graph, project_id=PID, now=T0 + timedelta(hours=1))
    [request] = await graph.query("MATCH (r:ClaimReviewRequest) RETURN r.fqn AS fqn")
    await _lease(graph, run="run-1", at=T0 + timedelta(hours=1))
    await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
        ReviewOutcome(request_fqn=str(request["fqn"]), kind=OUTCOME_ANSWERED, answer_json="{}"),
    ])

    again = await sweep_claim_reviews(graph, project_id=PID, now=T0 + timedelta(hours=2))

    assert (first.raised, again.raised, again.already) == (1, 0, 1)


@pytest.mark.requirement("R-KR-35", "R-KR-36")
class TestTheQueueSaysWhyARequestWaits:
    """Why a request waits is a field the outcome writes, never a reading of its cause (KC-2.9)."""

    async def test_a_run_that_reached_no_worker_marks_the_wait_and_a_lease_takes_it_away(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        await _lease(graph, run="run-1")
        said_at = T0 + timedelta(hours=1, minutes=5)

        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=fqn, kind=OUTCOME_UNREACHED, cause="no worker took it"),
        ], now=said_at)

        waiting = await _status(graph, fqn)
        assert (waiting["status"], waiting["waiting_for"], waiting["cause_at"]) == (
            "pending", WAITING_FOR_WORKER, said_at.isoformat(),
        )
        await _lease(graph, run="run-2", at=said_at + timedelta(hours=1))
        assert "waiting_for" not in await _status(graph, fqn), "a run is trying it now"

    async def test_a_mark_speaks_for_the_project_until_a_run_reaches_a_reviewer_after_it(
        self, graph: Neo4jRepository,
    ) -> None:
        """KR-21: the marked request may sit at the back of the queue for days; an answer to another
        request of the project after the mark is the run reaching a reviewer, and the mark — left on
        its request untouched — stops being the project's state."""
        stuck = await _request(graph, await _entry(graph, "stuck"))
        await _lease(graph, run="run-1", at=T0 + timedelta(hours=1))
        said_at = T0 + timedelta(hours=1, minutes=1)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=stuck, kind=OUTCOME_UNREACHED, cause="no worker took it"),
        ], now=said_at)
        [marked] = await knowledge_review_health(graph, now=said_at + timedelta(minutes=1))
        assert (marked.state, marked.state_reason, marked.waiting_for_worker) == (
            WAITING_FOR_WORKER_STATE, "no worker took it", 1,
        ), "control: nothing ended after the mark"

        taken = await _request(graph, await _entry(graph, "taken"))
        # Inside the marked request's own wait (`UNREACHED_WAIT`): the next run takes the other one.
        lease = await _lease(graph, run="run-2", at=said_at + timedelta(minutes=2))
        assert [item.request_fqn for item in lease.items] == [taken]
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-2", outcomes=[
            ReviewOutcome(request_fqn=taken, kind=OUTCOME_ANSWERED, answer_json="{}"),
        ], now=said_at + timedelta(minutes=3))

        [health] = await knowledge_review_health(graph, now=said_at + timedelta(minutes=4))

        assert (health.state, health.state_reason, health.waiting, health.waiting_for_worker) == (
            "working", "", 1, 0,
        )
        assert (await _status(graph, stuck))["waiting_for"] == WAITING_FOR_WORKER, (
            "the mark is a fact about its request and stays on it"
        )

    async def test_a_failed_attempt_waits_to_retry_and_the_last_one_ends_with_its_time(
        self, graph: Neo4jRepository,
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        at = T0 + timedelta(hours=1)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            run = f"run-{attempt}"
            await _lease(graph, run=run, at=at)
            at += timedelta(minutes=5)
            await record_claim_review_outcomes(graph, project_id=PID, run_id=run, outcomes=[
                ReviewOutcome(request_fqn=fqn, kind=OUTCOME_FAILED, cause=f"broke {attempt}"),
            ], now=at)
            if attempt < MAX_ATTEMPTS:
                waiting = await _status(graph, fqn)
                assert (waiting["status"], waiting["waiting_for"]) == ("pending", WAITING_FOR_RETRY)
                at += timedelta(hours=2)
        ended = await _status(graph, fqn)
        assert ended["status"] == "failed"
        assert "waiting_for" not in ended
        assert ended["cause_at"] == at.isoformat(), "a failure's end is when its last attempt said so"

    async def test_every_project_s_health_is_read_off_the_graph(self, graph: Neo4jRepository) -> None:
        stuck = await _request(graph, await _entry(graph, "x"))
        answered = await _request(graph, await _entry(graph, "y"))
        await _lease(graph, run="run-1")
        said_at = T0 + timedelta(hours=1, minutes=5)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=stuck, kind=OUTCOME_UNREACHED, cause="no worker took it"),
            ReviewOutcome(request_fqn=answered, kind=OUTCOME_ANSWERED, answer_json="{}"),
        ], now=said_at)
        other = "99999999-9999-9999-9999-999999999999"
        await _request_in(other, graph, "z", raised=T0)

        health = {h.project_id: h for h in await knowledge_review_health(graph, now=said_at)}

        mine = health[PID]
        assert (mine.state, mine.state_reason, mine.waiting, mine.verdicts) == (
            "waiting_for_worker", "no worker took it", 1, 1,
        )
        assert health[other].state == "working"

    async def test_what_waits_and_what_went_today_are_counted_by_kind(self, graph: Neo4jRepository) -> None:
        """KR-23: code tasks, pairs and probes are three different things a day's budget goes to, and the
        panel says each — what waits, and what the reviewer was handed today."""
        for name in ("c1", "c2"):
            await _request(graph, await _entry(graph, name))
        other = await _entry(graph, "other")
        for name in ("p1", "p2", "p3"):
            await _pair_request(graph, await _entry(graph, name), other)
        await graph.query(
            "UNWIND range(1, 3) AS n CREATE (:ClaimReviewProbe {project_id: $pid, fqn: $pid + '::probe/' + n, "
            "status: CASE WHEN n = 3 THEN 'answered' ELSE 'pending' END, "
            "taken_at: CASE WHEN n = 3 THEN $taken ELSE null END})",
            pid=PID, taken=(T0 + timedelta(minutes=30)).isoformat(),
        )
        lease = await _lease(graph, run="run-1", limit=3)
        assert len(lease.items) == 3

        [mine] = [h for h in await knowledge_review_health(graph, now=T0 + timedelta(hours=2)) if h.project_id == PID]

        assert (mine.waiting, mine.waiting_code, mine.waiting_pairs, mine.probes_waiting) == (5, 2, 3, 2)
        assert (mine.taken_today_code, mine.taken_today_pairs, mine.probes_today) == (2, 1, 1), (
            "the code tasks go first, then a pair (KR-23); the probe answered today is the measurement's"
        )

    async def test_the_settings_line_and_the_health_read_one_queue_alike(self, graph: Neo4jRepository) -> None:
        """KR-27: two screens, one queue, one rule — on a real store, where a statement that spelled the
        rule its own way would show. A request raised before tasks were named is a code task on both."""
        for name in ("c1", "c2"):
            await _request(graph, await _entry(graph, name))
        unnamed = await _request(graph, await _entry(graph, "old"))
        await graph.query("MATCH (r:ClaimReviewRequest {fqn: $fqn}) REMOVE r.task", fqn=unnamed)
        other = await _entry(graph, "other")
        for name in ("p1", "p2", "p3"):
            await _pair_request(graph, await _entry(graph, name), other)
        lease = await _lease(graph, run="run-1", limit=4)
        assert len(lease.items) == 4
        moment = T0 + timedelta(hours=2)

        [panel] = [h for h in await knowledge_review_health(graph, now=moment) if h.project_id == PID]
        line = await knowledge_review_queue(graph, project_id=PID, now=moment)

        assert (panel.waiting, panel.waiting_code, panel.waiting_pairs) == (6, 3, 3), "the control"
        assert (line.waiting, line.waiting_code, line.waiting_pairs) == (
            panel.waiting, panel.waiting_code, panel.waiting_pairs,
        )
        take_pairs = sum(item.task == KNOWLEDGE_REVIEW_TASK_PAIR for item in lease.items)
        assert 0 < take_pairs < len(lease.items)
        assert (panel.taken_today_code, panel.taken_today_pairs) == (len(lease.items) - take_pairs, take_pairs)
        assert (line.taken_today_code, line.taken_today_pairs, line.probes_today) == (
            panel.taken_today_code, panel.taken_today_pairs, panel.probes_today,
        )



@pytest.mark.requirement("R-KR-53")
class TestADailyBudgetBoundsWhatTheReviewerIsGiven:
    """KC-2.18: the project's budget is a number of entries handed to the reviewer per UTC day. The
    lease enforces it — the one place every run, live or calibration, takes its work."""

    async def _three_due(self, graph: Neo4jRepository) -> list[str]:
        return [
            await _request(graph, await _entry(graph, name), raised=T0 + timedelta(minutes=i))
            for i, name in enumerate(("a", "b", "c"))
        ]

    @pytest.mark.parametrize("size", [2, 4])
    async def test_a_ready_class_on_another_line_keeps_its_share(self, graph: Neo4jRepository, size: int) -> None:
        whole_line = f"{PID}::branch/{REPO}/whole"
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="whole", tip_sha="c-whole")
        for i in range(12):
            change = await _entry(graph, f"change-{i}")
            pair = await _entry(graph, f"pair-{i}")
            whole = await _entry(graph, f"whole-{i}")
            await _request(graph, change)
            later = T0 + timedelta(minutes=1)
            await _pair_request(graph, pair, change, line=FEAT, raised=later)
            await _request(graph, whole, line=whole_line, reasons=(REASON_OLD_BASE,), raised=later)

        taken = []
        for firing in range(10):
            leases = await asyncio.gather(*(
                _lease(graph, run=f"run-{firing}-{slot}", limit=size, daily=10) for slot in range(2)
            ))
            for lease in leases:
                taken.extend(_names(lease))
            if len(taken) >= 10:
                break

        assert len(taken) == len(set(taken)) == 10
        assert sorted(name.split("-")[0] for name in taken) == ["change"] * 7 + ["pair"] * 2 + ["whole"]

    async def test_a_lease_takes_no_more_than_what_is_left_of_the_day(self, graph: Neo4jRepository) -> None:
        await self._three_due(graph)

        first = await _lease(graph, run="run-1", limit=5, daily=2)
        second = await _lease(graph, run="run-2", limit=5, daily=2, at=T0 + timedelta(hours=2))

        assert (len(first.items), len(second.items)) == (2, 0)
        assert (first.budget_left, second.budget_left) == (0, 0)

    async def test_the_oldest_place_can_reach_an_unshown_request_beyond_the_class_heads(
        self, graph: Neo4jRepository,
    ) -> None:
        older = T0 - timedelta(days=2)
        oldest = await _entry(graph, "oldest-request")
        await _request(graph, oldest, raised=older)
        for i in range(12):
            change = await _entry(graph, f"change-{i}")
            pair = await _entry(graph, f"pair-{i}")
            fqn = await _request(graph, change)
            await graph.query("MATCH (r:ClaimReviewRequest {fqn: $fqn}) SET r.delivered = 1", fqn=fqn)
            await _pair_request(graph, pair, change, line=FEAT)

        taken = []
        for i in range(10):
            result = await _lease(graph, run=f"run-{i}", limit=1, daily=10)
            taken.extend(item.entry_fqn for item in result.items)

        assert len(taken) == 10
        assert oldest in taken

    @pytest.mark.parametrize("probes_due", [0, 1, 5])
    async def test_two_competing_leases_share_the_budget_without_reserving_empty_places(
        self, graph: Neo4jRepository, probes_due: int,
    ) -> None:
        for i in range(10):
            await _request(graph, await _entry(graph, f"ordinary-{i}"))
        for i in range(probes_due):
            await _probe(graph, await _entry(graph, f"probe-{i}"))

        ordinary, calibration = await asyncio.gather(
            _lease(graph, run="ordinary", limit=10, daily=10),
            _lease(graph, run="calibration", limit=10, daily=10, probes=True),
        )

        assert len(calibration.items) == min(2, probes_due)
        assert len(ordinary.items) + len(calibration.items) == 10
        assert (await spent_today(graph, [PID], day=T0.date().isoformat()))[PID] == 10

    async def test_probes_use_all_available_places_when_ordinary_work_is_quiet(self, graph: Neo4jRepository) -> None:
        for i in range(5):
            await _probe(graph, await _entry(graph, f"probe-{i}"))
        await _request(graph, await _entry(graph, "quiet"), not_before=T0 + timedelta(days=1))

        calibration = await _lease(graph, probes=True, limit=5, daily=5)

        assert len(calibration.items) == 5

    async def test_a_pair_closed_before_handoff_returns_its_place_to_the_same_run(
        self, graph: Neo4jRepository,
    ) -> None:
        a, b, c, d = [await _entry(graph, name) for name in "abcd"]
        answered = await _pair_request(graph, a, b)
        first = await _lease(graph, run="first", limit=1)
        [item] = first.items
        assert item.request_fqn == answered
        await record_claim_review_outcomes(
            graph, project_id=PID, run_id=first.run_id, now=T0 + timedelta(hours=1),
            outcomes=[ReviewOutcome(
                request_fqn=answered, kind=OUTCOME_ANSWERED, answer_json='{"relation":"alongside"}',
                reviewed_hash=item.current_hash, other_reviewed_hash=item.other_entry_hash,
            )],
        )
        duplicate = await _pair_request(graph, b, a, raised=T0 + timedelta(hours=2))
        new_pair = await _pair_request(graph, c, d, raised=T0 + timedelta(hours=3))
        for name in ("change-one", "change-two"):
            await _request(graph, await _entry(graph, name))
        at = T0 + timedelta(days=1, hours=1)

        assert len((await _lease(graph, run="ordinary", limit=1, daily=2, at=at)).items) == 1
        replacement = await _lease(graph, run="replacement", limit=1, daily=2, at=at)

        assert [row.request_fqn for row in replacement.items] == [new_pair]
        assert replacement.closed == 1 and replacement.budget_left == 0
        assert (await _status(graph, duplicate))["status"] == "obsolete"

    async def test_fractional_probe_share_counts_working_days_only(self, graph: Neo4jRepository) -> None:
        await _probe(graph, await _entry(graph, "probe"))
        for i in range(8):
            await _request(graph, await _entry(graph, f"ordinary-{i}"))
        for day in (0, 2, 4, 6, 8, 10):
            at = T0 + timedelta(days=day, hours=1)
            ordinary, probe = await asyncio.gather(
                _lease(graph, run=f"ordinary-{day}", daily=1, at=at),
                _lease(graph, run=f"probe-{day}", daily=1, at=at, probes=True),
            )
            if day == 0:
                # The first day found no worker. Its place comes back and its fraction carries nothing.
                await record_claim_review_outcomes(
                    graph, project_id=PID, run_id=ordinary.run_id, now=at + timedelta(minutes=1),
                    outcomes=[ReviewOutcome(request_fqn=ordinary.items[0].request_fqn, kind=OUTCOME_UNREACHED)],
                )
            assert (len(ordinary.items), len(probe.items)) == ((0, 1) if day == 10 else (1, 0))

    async def test_the_next_utc_day_has_its_budget_again(self, graph: Neo4jRepository) -> None:
        await self._three_due(graph)
        today = await _lease(graph, run="run-1", limit=5, daily=2)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED, answer_json="{}")
            for item in today.items
        ], now=T0 + timedelta(hours=1, minutes=1))

        tomorrow = await _lease(graph, run="run-2", limit=5, daily=2, at=T0 + timedelta(days=1))

        assert (len(tomorrow.items), tomorrow.budget_left) == (1, 1)

    async def test_a_calibration_s_probes_spend_the_same_budget(self, graph: Neo4jRepository) -> None:
        """The budget is the reviewer's work, whatever it is for: probes taken today count."""
        await self._three_due(graph)
        # A probe as its lease leaves it: every writer of a probe gives it a status, and the day's count seeks a
        # project's probes by `(project_id, status)` (KR-38) — a probe with none is one the product never holds.
        await graph.query(
            "CREATE (:ClaimReviewProbe {fqn: $f, project_id: $pid, status: 'leased', taken_at: $at})",
            f=f"{PID}::claim-review-probe/x/1", pid=PID, at=(T0 + timedelta(minutes=30)).isoformat(),
        )

        lease = await _lease(graph, run="run-1", limit=5, daily=2)

        assert len(lease.items) == 1

    async def test_no_budget_is_no_limit(self, graph: Neo4jRepository) -> None:
        """Control: the same queue without a budget hands out all three."""
        await self._three_due(graph)

        lease = await _lease(graph, run="run-1", limit=5)

        assert (len(lease.items), lease.budget_left) == (3, None)

    async def test_work_that_never_reached_the_reviewer_gives_its_budget_back(
        self, graph: Neo4jRepository,
    ) -> None:
        await self._three_due(graph)
        taken = await _lease(graph, run="run-1", limit=5, daily=2)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=item.request_fqn, kind=OUTCOME_UNREACHED, cause="no worker took it")
            for item in taken.items
        ], now=T0 + timedelta(hours=1, minutes=1))

        again = await _lease(graph, run="run-2", limit=5, daily=2, at=T0 + timedelta(hours=2))

        assert len(again.items) == 2, "a job no worker took cost nothing"

    async def test_two_runs_at_once_share_one_budget(self, graph: Neo4jRepository) -> None:
        """Two lines, two runs leasing together: the budget is the project's, not each run's."""
        await _entry(graph, "a")
        await _request(graph, f"{PID}::knowledge/note/a", line=MAIN)
        await _entry(graph, "b")
        await _request(graph, f"{PID}::knowledge/note/b", line=FEAT)

        leases = await asyncio.gather(
            _lease(graph, run="run-1", limit=5, daily=1),
            _lease(graph, run="run-2", limit=5, daily=1),
        )

        assert sum(len(lease.items) for lease in leases) == 1


@pytest.mark.requirement("R-KR-53")
class TestAProjectSQueueIsReadWithWhatItSpentToday:
    """KC-2.18: the settings page says what waits and what was spent since the UTC day began; the
    dispatch reads what was spent per project beside what is due."""

    async def test_the_queue_counts_what_waits_and_what_was_handed_out_today(
        self, graph: Neo4jRepository,
    ) -> None:
        for i, name in enumerate(("a", "b", "c")):
            await _request(graph, await _entry(graph, name), raised=T0 + timedelta(minutes=i))
        await _lease(graph, run="run-1", limit=2)

        queue = await knowledge_review_queue(graph, project_id=PID, now=T0 + timedelta(hours=2))
        [due] = await due_claim_review_projects(graph, limit=5, now=T0 + timedelta(hours=2))
        tomorrow = await knowledge_review_queue(graph, project_id=PID, now=T0 + timedelta(days=1))

        assert (queue.waiting, queue.probes_waiting, queue.taken_today, queue.paused_at) == (3, 0, 2, "")
        assert due.taken_today == 2
        assert tomorrow.taken_today == 0, "a new UTC day starts from nothing"


@pytest.mark.requirement("R-KR-53")
class TestAReviewAPersonAsksForGoesFirstAndOutsideTheBudget:
    """A person names entries to review now (`request_claim_reviews`): their open requests are taken
    before anything else and spend none of the project's daily budget — a lease takes them even when
    the day's budget is gone. What is not open (answered, never raised) is named back, not raised."""

    async def _due(self, graph: Neo4jRepository, *names: str) -> dict[str, str]:
        return {
            name: await _request(graph, await _entry(graph, name), raised=T0 + timedelta(minutes=i))
            for i, name in enumerate(names)
        }

    async def test_a_requested_review_is_taken_before_older_ones(self, graph: Neo4jRepository) -> None:
        await self._due(graph, "a", "b", "c")

        asked = await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/c"], requested_by="user-7",
            now=T0 + timedelta(minutes=50),
        )
        lease = await _lease(graph, run="run-1", limit=1)

        assert (asked.requested, asked.not_waiting) == ([f"{PID}::knowledge/note/c"], [])
        assert _names(lease) == ["c"], "the oldest change waits behind what a person asked for"

    async def test_a_requested_review_is_taken_when_the_day_s_budget_is_spent_and_costs_none_of_it(
        self, graph: Neo4jRepository,
    ) -> None:
        await self._due(graph, "a", "b", "c")
        spent = await _lease(graph, run="run-1", limit=5, daily=1)
        await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/c"], requested_by="user-7",
            now=T0 + timedelta(minutes=55),
        )

        asked = await _lease(graph, run="run-2", limit=5, daily=1, at=T0 + timedelta(hours=2))
        # While run-2 still holds c: what remains is unrequested, and the day's budget is spent.
        after = await _lease(graph, run="run-3", limit=5, daily=1, at=T0 + timedelta(hours=2, minutes=10))
        day = (T0 + timedelta(hours=2)).replace(hour=0).isoformat()

        assert (_names(spent), spent.budget_left) == (["a"], 0)
        assert _names(asked) == ["c"], "a review a person asked for is not held by the budget"
        assert asked.budget_left == 0
        assert _names(after) == [], "control: unrequested work still waits for tomorrow"
        assert (await spent_today(graph, [PID], day=day))[PID] == 1, "the requested review cost nothing"

    async def test_an_entry_with_no_open_request_is_named_back_not_raised(self, graph: Neo4jRepository) -> None:
        due = await self._due(graph, "a", "answered")
        await _entry(graph, "never")
        await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/answered"], requested_by="u",
            now=T0 + timedelta(minutes=10),
        )
        taken = await _lease(graph, run="run-1", limit=1)
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
            ReviewOutcome(request_fqn=due["answered"], kind=OUTCOME_ANSWERED, answer_json="{}"),
        ])

        asked = await request_claim_reviews(
            graph, project_id=PID,
            entry_fqns=[f"{PID}::knowledge/note/{n}" for n in ("a", "answered", "never")],
            requested_by="user-7", now=T0 + timedelta(hours=2),
        )

        assert _names(taken) == ["answered"]
        assert asked.requested == [f"{PID}::knowledge/note/a"]
        assert asked.not_waiting == [f"{PID}::knowledge/note/answered", f"{PID}::knowledge/note/never"]
        rows = await graph.query("MATCH (r:ClaimReviewRequest) RETURN count(r) AS n")
        assert rows[0]["n"] == 2, "nothing is raised for an entry no review waits for"

    async def test_a_newer_state_of_the_same_subject_keeps_what_a_person_asked(
        self, graph: Neo4jRepository,
    ) -> None:
        """Live 2026-10-12: the hourly sweep raised a code task for three asked-for entries whose code had
        moved, obsoleted their asked-for requests, and the person's request was gone. The request is
        about the entry on its line, so the newer state of the same subject carries it on."""
        asked_entry, other_entry = await _entry(graph, "c"), await _entry(graph, "d")
        first = {e: await _request(graph, e) for e in (asked_entry, other_entry)}
        await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[asked_entry], requested_by="user-7", now=T0 + timedelta(minutes=10),
        )
        newer = {
            e: RequestSpec(
                entry_fqn=e, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="moved",
                reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(),
            )
            for e in (asked_entry, other_entry)
        }
        await _raise(graph, PID, list(newer.values()), (T0 + timedelta(minutes=20)).isoformat())

        olds = {e: await _status(graph, first[e]) for e in first}
        news = {e: await _status(graph, request_fqn(PID, spec)) for e, spec in newer.items()}
        assert {e: s["status"] for e, s in olds.items()} == {asked_entry: "obsolete", other_entry: "obsolete"}
        assert (news[asked_entry].get("requested_by"), news[asked_entry].get("requested_at")) == (
            "user-7", (T0 + timedelta(minutes=10)).isoformat(),
        )
        assert "requested_at" not in news[other_entry], "control: nobody asked for the other entry"

    async def test_a_request_through_one_project_marks_nothing_of_another(self, graph: Neo4jRepository) -> None:
        """The route checks the caller's right on ITS project; naming another project's entries there
        must not spend that project's reviewer outside its budget."""
        foreign = await _request_in(OTHER, graph, "o1", raised=T0)
        foreign_entry = f"{OTHER}::knowledge/note/o1"

        asked = await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[foreign_entry], requested_by="user-7", now=T0 + timedelta(minutes=10),
        )

        assert (asked.requested, asked.not_waiting) == ([], [foreign_entry])
        assert "requested_at" not in await _status(graph, foreign)

    async def test_the_dispatch_and_the_settings_page_see_what_was_asked(self, graph: Neo4jRepository) -> None:
        await self._due(graph, "a", "b", "c")
        await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/{n}" for n in ("b", "c")],
            requested_by="user-7", now=T0 + timedelta(minutes=10),
        )
        # Asked again by someone else: the first asker and time stay, a retried request changes nothing.
        again = await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[f"{PID}::knowledge/note/c"],
            requested_by="user-9", now=T0 + timedelta(minutes=20),
        )

        [due] = await due_claim_review_projects(graph, limit=5, now=T0 + timedelta(hours=1))
        queue = await knowledge_review_queue(graph, project_id=PID, now=T0 + timedelta(hours=1))
        status = await _status(graph, request_fqn(PID, RequestSpec(
            entry_fqn=f"{PID}::knowledge/note/c", line_fqn=MAIN, incarnation="1", entry_hash="h1",
            code_signature="", reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(),
        )))

        assert (due.due, due.requested) == (3, 2)
        assert (queue.waiting, queue.requested) == (3, 2)
        assert again.requested == [f"{PID}::knowledge/note/c"]
        assert (status["requested_by"], status["requested_at"]) == ("user-7", (T0 + timedelta(minutes=10)).isoformat())
