"""The knowledge reviewer is measured on the code task too (KC-2.6, KC-2.30, KC-2.36), against a real
Neo4j.

The set of pairs measures what the reviewer says of two entries; the old base is reviewed by code
tasks. The code half of the set asks, in the old base's form (no diff):

* an entry the base declares replaced, bound to code, at its line's code no older than the
  declaration — a right answer marks it;
* entries whose code has not moved since they were written, each asked twice — plainly and with the
  diff of a change it describes (R-KR-08, which needs no known answer);
* calibration fixtures — the known answer «holds» R-KR-51 and R-KR-10 are judged by
  (`test_a_fixture_is_asked_as_an_entry_and_delivered_to_nobody_neo4j.py`, and the rule in
  `tests/unit/test_graph_service/test_a_fixture_set_is_judged_only_under_its_control.py`).

A finished set of an older form is drawn again under the same reviewer: its fixtures are asked, and
every other answer it gave is carried while its entries hold the texts it read.

WHAT TURNS THESE RED: an entry asked whether it holds whose code moved, that waits for its writer's
work, that a declaration calls replaced, or that names no code; a replaced entry asked on code older
than its declaration, or that review set aside on its line (the queue would close it); a code probe
not leased as a code task in the old base's form; its answer scored as a pair's; the plain halves of
the twins read as R-KR-51's share; a running set without code probes never given them, or given them
twice; a set of an older form drawn again with nothing to ask, asked again in whole, or carrying an
answer about a text that changed since.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import TIER_AGENT, TIER_SHORT
from ai_council_shared.knowledge_review import (
    PROMPT_PART_AGENT,
    PROMPT_PART_SHORT_PAIR,
    REASON_OLD_BASE,
    knowledge_review_prompt_parts,
    tier_of,
)
from ai_council_shared.work_budget import day_start
from graph_service.domain import claim_review_calibration
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_review_calibration import (
    CALIBRATION_SHAPE,
    CODE_HOLDS_TO_DRAW,
    FIXTURE_PROBE_KINDS,
    PROBE_CODE_HOLDS,
    PROBE_CODE_HOLDS_WITH_DIFF,
    PROBE_CODE_OUTDATED,
    PROBE_FIXTURE_OUTDATED,
    SCORE_FORM,
    build_calibration,
    calibration_standings,
    due_calibration_probes,
    ensure_calibrations,
    request_calibration,
    settle_calibrations,
)
from graph_service.domain.claim_review_queue import (
    CALIBRATION_DONE,
    CALIBRATION_RUNNING,
    OUTCOME_ANSWERED,
    SPENT_CYPHER,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import REASON_CODE_CHANGED, RequestSpec, _raise, sweep_claim_reviews
from graph_service.domain.supersessions import declare_supersession
from graph_service.domain.uncommitted import STATE_READ, TreeState, record_written_over
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-51")]

PID = "77777777-1111-2222-3333-444444444444"
REPO = "77777777-5555-6666-7777-888888888888"
MAIN = f"{PID}::branch/{REPO}/main"
T0 = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)
COMMITTED = "2026-10-05T00:00:00+00:00"
LEASE = timedelta(minutes=30)
PROMPT, MODEL = "kr-live-prompt", "claude-sonnet-5"


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


STALE, NEWER = _fqn("ttl-hour"), _fqn("ttl-day")
LATE, LATE_NEWER = _fqn("declared-after-the-code"), _fqn("its-replacement")
SET_ASIDE, SET_ASIDE_NEWER = _fqn("set-aside"), _fqn("set-aside-replacement")
UNBOUND, UNBOUND_NEWER = _fqn("names-no-code"), _fqn("names-no-code-either")
ON_DEV, ON_DEV_NEWER = _fqn("on-a-line-of-unknown-age"), _fqn("on-dev-too")
FRESH = [_fqn(f"fresh-{i}") for i in range(2)]
MOVED, WAITING = _fqn("code-moved"), _fqn("waits-for-work")
NO_TREE, FILE_MOVED = _fqn("written-without-the-hook"), _fqn("its-file-moved-elsewhere")
F, G, H = "python_function/m.f", "python_function/m.g", "python_function/m.h"
#: A function in another file: its own position never moves, the file around it does.
K = "python_function/n.k"


async def _file(repo: Neo4jRepository, path: str, fingerprint: str) -> None:
    await repo.query(
        "MERGE (f:Entity:File {fqn: $fqn}) SET f.project_id = $pid, f.path = $path, f.name = $name, "
        "f.file_fingerprint = $fp",
        fqn=f"{PID}::file/{path}", pid=PID, path=path, name=path.rsplit("/", 1)[-1], fp=fingerprint,
    )


async def _written_with_its_code(repo: Neo4jRepository, fqn: str) -> None:
    """The writer's hook after the write, over a clean tree (KC-2.29): what `record_written_over` keeps
    is every file the entry is about as the line had it then."""
    await record_written_over(
        repo, project_id=PID, entry_fqn=fqn,
        tree=TreeState(state=STATE_READ, head="c-main", root="", dirty=(), truncated=False, fingerprints={}),
    )


async def _function(repo: Neo4jRepository, identity: str, fingerprint: str, path: str = "ai-council/m.py") -> None:
    name = identity.rsplit(".", 1)[-1]
    await repo.upsert_node("Function", f"{PID}::{identity}", {
        "project_id": PID, "name": name, "file_path": path, "ast_fingerprint": fingerprint,
        "start_line": 1, "end_line": 9,
    })


async def _entry(
    repo: Neo4jRepository, fqn: str, *documents: str, branch: str = "main", **props: Any,  # noqa: ANN401
) -> None:
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": fqn.rsplit("/", 1)[-1], "type": "note", "content": "how m works",
        "content_hash": f"h-{fqn.rsplit('/', 1)[-1]}", **props,
    })
    await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                       anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=f"c-{branch}")])
    for identity in documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (d:Entity {fqn: $d}) MERGE (k)-[:DOCUMENTS]->(d)",
            k=fqn, d=f"{PID}::{identity}",
        )


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """``main`` at a commit made after the declarations of T0; a reviewer answers its live queue."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            # The draw of fixtures reads the base through the project index the product creates at start.
            await repo._ensure_indexes()  # noqa: SLF001
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                tip_sha="c-main",
            )
            await repo.query("MATCH (b:Branch {fqn: $b}) SET b.tip_committed_at = $at", b=MAIN, at=COMMITTED)
            # A line whose tip's commit time nobody recorded: how its code orders against a
            # declaration is unknown.
            await upsert_branch(repo, project_id=PID, repo_id=REPO, name="dev", tip_sha="c-dev")
            for identity, fingerprint in ((F, "fp-f"), (G, "fp-g"), (H, "fp-h")):
                await _function(repo, identity, fingerprint)
            await _function(repo, K, "fp-k", path="ai-council/n.py")
            await _file(repo, "ai-council/m.py", "fp-m-1")
            await _file(repo, "ai-council/n.py", "fp-n-1")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _world(repo: Neo4jRepository, *, fresh: list[str] = FRESH) -> None:
    for fqn in (STALE, NEWER, LATE, LATE_NEWER, SET_ASIDE, SET_ASIDE_NEWER, MOVED):
        await _entry(repo, fqn, F if fqn != MOVED else H)
    for fqn in (UNBOUND, UNBOUND_NEWER):
        await _entry(repo, fqn)
    for fqn in (ON_DEV, ON_DEV_NEWER):
        await _entry(repo, fqn, F, branch="dev")
    for fqn in fresh:
        await _entry(repo, fqn, G)
    await _entry(repo, WAITING, G)
    await _entry(repo, NO_TREE, G)
    await _entry(repo, FILE_MOVED, K)
    for fqn in (STALE, NEWER, LATE, LATE_NEWER, SET_ASIDE, SET_ASIDE_NEWER, MOVED, UNBOUND, UNBOUND_NEWER,
                ON_DEV, ON_DEV_NEWER, *fresh, FILE_MOVED):
        await _written_with_its_code(repo, fqn)
    await declare_supersession(repo, PID, STALE, NEWER, "f takes a day now", T0.isoformat())
    await declare_supersession(repo, PID, LATE, LATE_NEWER, "replaced", "2026-10-06T00:00:00+00:00")
    await declare_supersession(repo, PID, SET_ASIDE, SET_ASIDE_NEWER, "replaced", T0.isoformat())
    await declare_supersession(repo, PID, UNBOUND, UNBOUND_NEWER, "replaced", T0.isoformat())
    await declare_supersession(repo, PID, ON_DEV, ON_DEV_NEWER, "replaced", T0.isoformat())
    # The sweep writes each entry the code it was written on (detection 0).
    await sweep_claim_reviews(repo, project_id=PID, quiet_window=timedelta(0))
    # Since then: h moved under MOVED, review marked SET_ASIDE outdated on main (R-KR-49), and WAITING
    # was edited over work its writer has not committed (R-KR-54, the shape `record_written_over` keeps).
    await _function(repo, H, "fp-h-2")
    # And n.py changed around k, whose own position did not: what FILE_MOVED is about moved.
    await _file(repo, "ai-council/n.py", "fp-n-2")
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}) SET k.uncommitted_state = 'read', k.uncommitted_files = $files",
        k=WAITING, files=json.dumps({"ai-council/m.py": {"was": "fp-file-1", "work": "fp-file-2"}}),
    )
    await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $k})-[:HAS_CLAIM]->(c:KnowledgeClaim) SET c.outdated = 'true'",
        k=SET_ASIDE,
    )
    await _live_reviewer(repo)


async def _live_reviewer(repo: Neo4jRepository) -> None:
    """A live answer — the reviewer a measurement counts for."""
    live = _fqn("live")
    await _entry(repo, live)
    spec = RequestSpec(entry_fqn=live, line_fqn=MAIN, incarnation="1", entry_hash="h-live",
                       code_signature="", reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat())
    await _raise(repo, PID, [spec], T0.isoformat())
    at = datetime.now(UTC)
    lease = await lease_claim_reviews(repo, project_id=PID, run_id="live", limit=5, lease_for=LEASE, now=at)
    await record_claim_review_outcomes(repo, project_id=PID, run_id="live", now=at, outcomes=[
        ReviewOutcome(request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED, answer_json=_code(i.entry_fqn, "yes"),
                      answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=PROMPT)
        for i in lease.items
    ])


def _code(entry: str, still_holds: str) -> str:
    """A code task's verdict as the run stores it."""
    return json.dumps({
        "form": "code", "entry_fqn": entry, "other_entry_fqn": "", "task": "1", "outcome": "reviewed",
        "reason": "", "kind": "code_description", "still_holds": still_holds, "divergence": "",
        "relation": "", "what": "w" if still_holds == "no" else "",
        "grounds": [{"source": "code", "ref": "", "quote": "q"}], "checked_symbols": ["f"],
    })


def _pair(entry: str, other: str) -> str:
    return json.dumps({
        "form": "pair", "entry_fqn": entry, "other_entry_fqn": other, "task": "1", "outcome": "reviewed",
        "reason": "", "kind": "", "still_holds": "", "divergence": "", "relation": "alongside", "what": "",
        "grounds": [{"source": "other_entry", "ref": "", "quote": "q"}], "checked_symbols": [],
    })


async def _code_probes(repo: Neo4jRepository, kind: str = "") -> dict[str, dict[str, Any]]:
    """The code probes asked without a diff (the twins asked with one with ``kind``), by entry."""
    rows = await repo.query(
        "MATCH (p:ClaimReviewProbe) WHERE p.task = 'code' AND "
        "CASE WHEN $kind = '' THEN p.kind <> $twin ELSE p.kind = $kind END RETURN properties(p) AS p",
        kind=kind, twin=PROBE_CODE_HOLDS_WITH_DIFF,
    )
    return {row["p"]["entry_fqn"]: dict(row["p"]) for row in rows}


async def _answer_all(repo: Neo4jRepository, code: dict[str, str], *, at: datetime) -> None:
    """Answer every probe the run leases: code probes as ``code`` says (default «yes»), pairs alongside."""
    while True:
        lease = await lease_claim_reviews(repo, project_id=PID, run_id=f"cal-{at:%H%M%S%f}", limit=50,
                                          lease_for=LEASE, now=at, probes=True)
        if not lease.items:
            return
        await record_claim_review_outcomes(repo, project_id=PID, run_id=f"cal-{at:%H%M%S%f}", now=at, probes=True,
                                           outcomes=[
            ReviewOutcome(
                request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED,
                answer_json=_code(i.entry_fqn, code.get(i.entry_fqn, "yes")) if i.task == "code"
                else _pair(i.entry_fqn, i.other_entry_fqn),
                answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=PROMPT,
                # The hashes of the texts staged, as the run writes them (`KnowledgeReviewRunWorkflow`:
                # every answered pair on the stand carries the other's, 505 of 505 on 2026-10-16).
                reviewed_hash=i.current_hash, other_reviewed_hash=i.other_entry_hash,
            )
            for i in lease.items
        ])
        at += timedelta(seconds=1)


class TestTheCodeHalfOfTheSet:
    async def test_asks_the_replaced_entry_and_the_entries_whose_code_has_not_moved(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)

        report = await build_calibration(graph, PID, now=datetime.now(UTC))

        probes = await _code_probes(graph)
        assert {e: p["kind"] for e, p in probes.items()} == {
            STALE: PROBE_CODE_OUTDATED,
            # The replacements hold at their code as much as fresh entries do; one that names no code
            # (UNBOUND_NEWER) is no known answer.
            NEWER: PROBE_CODE_HOLDS, LATE_NEWER: PROBE_CODE_HOLDS, SET_ASIDE_NEWER: PROBE_CODE_HOLDS,
            FRESH[0]: PROBE_CODE_HOLDS, FRESH[1]: PROBE_CODE_HOLDS,
        }
        assert (report.code_outdated, report.code_holds) == (1, 5)
        for absent, why in ((LATE, "declared after the line's code"), (SET_ASIDE, "set aside on its line"),
                            (ON_DEV, "its line's code is of unknown age"),
                            (UNBOUND, "names no code"), (MOVED, "its code moved"),
                            (WAITING, "waits for its writer's work"),
                            (NO_TREE, "nothing says what code it was written with (KC-2.29)"),
                            (FILE_MOVED, "a file it is about changed since it was written (KC-2.29)")):
            assert absent not in probes, f"{absent} is asked — {why}"
        assert all(
            (p["task"], p["reasons"], p["line_fqn"], p["other_entry_fqn"]) == ("code", [REASON_OLD_BASE], MAIN, "")
            for p in probes.values()
        ), "a code probe is a code task in the old base's form, on its line"

    async def test_a_code_probe_is_leased_as_a_code_task_with_the_code_it_was_written_on(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)
        await build_calibration(graph, PID, now=datetime.now(UTC))

        lease = await lease_claim_reviews(graph, project_id=PID, run_id="cal", limit=50, lease_for=LEASE,
                                          now=datetime.now(UTC), probes=True)

        stale = next(i for i in lease.items if i.entry_fqn == STALE and i.task == "code")
        assert stale.reasons == (REASON_OLD_BASE,)
        assert [s.identity for s in stale.symbols] == [F]


class TestTheScore:
    async def test_counts_what_was_marked_and_says_too_few_answers_are_no_number(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)
        await build_calibration(graph, PID, now=datetime.now(UTC))

        await _answer_all(graph, {STALE: "no", FRESH[0]: "no", FRESH[1]: "not_checkable"}, at=datetime.now(UTC))
        await settle_calibrations(graph)

        cal = (await calibration_standings(graph))[PID]
        assert cal.state == CALIBRATION_DONE
        assert (cal.code_outdated, cal.code_marked, cal.code_holds, cal.code_wrong) == (1, 1, 5, 1)
        assert (cal.wrong_marks_per_100, cal.second_opinion_needed) == (None, None), (
            "five answers are no share the threshold can judge"
        )

    @pytest.mark.parametrize("wrong", [2, 1])
    async def test_the_plain_halves_of_the_twins_are_counted_and_never_read_as_r_kr_51(
        self, graph: Neo4jRepository, wrong: int,
    ) -> None:
        """33 entries «known to hold» asked plainly: their marks are counted either side of five per
        hundred and judge nothing — R-KR-51 is judged on fixtures only (KC-2.36), and a set that drew none
        says it measured none. Read as an older set drawn «written with its code», the same share is
        refuted by the set of 2026-10-14 (11 of 11, KC-2.30), and the set says so."""
        many = [_fqn(f"fresh-{i}") for i in range(30)]
        await _world(graph, fresh=many)
        await build_calibration(graph, PID, now=datetime.now(UTC))

        await _answer_all(graph, {entry: "no" for entry in many[:wrong]}, at=datetime.now(UTC))
        await settle_calibrations(graph)

        cal = (await calibration_standings(graph))[PID]
        assert cal.code_holds == 33
        assert cal.wrong_marks_per_100 == pytest.approx(100 * wrong / 33)
        assert (cal.code_holds_drawn, cal.drawn_fixtures) == ("derived_from_code", 0)
        assert (cal.fixture_wrong_per_100, cal.second_opinion_needed, cal.code_task_not_judged) == (None, None, "")
        await graph.query("MATCH (c:KnowledgeReviewCalibration) SET c.code_holds_drawn = 'written_with_code'")
        older = (await calibration_standings(graph))[PID]
        assert older.second_opinion_needed is None
        assert "11 of 11" in older.code_task_not_judged


    async def test_a_set_whose_known_answer_was_drawn_by_position_alone_is_shown_and_not_judged(
        self, graph: Neo4jRepository,
    ) -> None:
        """KC-2.29: every set drawn before kept no `code_holds_drawn`. Its entries «known to hold» were
        chosen by their code position alone, and on the first such set all 17 marks counted wrong were
        right when read against the code. Its share is still shown; R-KR-51 judges neither way by it."""
        many = [_fqn(f"fresh-{i}") for i in range(30)]
        await _world(graph, fresh=many)
        await build_calibration(graph, PID, now=datetime.now(UTC))
        drawn = await graph.query("MATCH (c:KnowledgeReviewCalibration) RETURN c.code_holds_drawn AS d")
        assert [row["d"] for row in drawn] == ["derived_from_code"]

        await _answer_all(graph, {entry: "no" for entry in many[:2]}, at=datetime.now(UTC))
        await settle_calibrations(graph)
        await graph.query("MATCH (c:KnowledgeReviewCalibration) REMOVE c.code_holds_drawn")

        cal = (await calibration_standings(graph))[PID]
        assert cal.wrong_marks_per_100 == pytest.approx(100 * 2 / 33), "the share is still shown"
        assert (cal.code_holds_drawn, cal.second_opinion_needed) == ("", None)


class TestASetDrawnBeforeTheCodeTask:
    async def test_is_given_its_code_probes_once(self, graph: Neo4jRepository) -> None:
        await _world(graph)
        await build_calibration(graph, PID, now=datetime.now(UTC))
        # As a set drawn before KC-2.6 stands: pair probes only, no code counts on the calibration.
        await graph.query("MATCH (p:ClaimReviewProbe) WHERE p.task = 'code' DETACH DELETE p")
        await graph.query(
            "MATCH (c:KnowledgeReviewCalibration) REMOVE c.drawn_code_holds, c.drawn_code_outdated",
        )
        assert await _code_probes(graph) == {}

        first = await ensure_calibrations(graph)
        second = await ensure_calibrations(graph)

        assert len(await _code_probes(graph)) == 6
        assert [(r.code_outdated, r.code_holds) for r in first] == [(1, 5)]
        assert second == [], "given once — a running set is not drawn again"

    @pytest.mark.parametrize("given_later", [True, False], ids=["given-to-a-running-set", "drawn-with-the-set"])
    async def test_its_code_probes_are_taken_before_the_pairs_it_holds(
        self, graph: Neo4jRepository, given_later: bool,
    ) -> None:
        """The code task is the work the budget is spent on — the old base is reviewed by it — and its
        wrong marks decide the second opinion, so the set asks it first (`build_calibration` draws it
        first). A code probe carries the old base's reason, to be put without a diff, and the requests'
        order ranks the old base last: on the stand 2026-10-12, 2 of 171 code probes were answered in
        three days of a running set while its pairs went on. Given later, the code probes are also the
        newer — the order by change puts them last a second time."""
        await _world(graph)
        await build_calibration(graph, PID, now=datetime.now(UTC))
        if given_later:
            await graph.query("MATCH (p:ClaimReviewProbe) WHERE p.task = 'code' DETACH DELETE p")
            await graph.query(
                "MATCH (c:KnowledgeReviewCalibration) REMOVE c.drawn_code_holds, c.drawn_code_outdated",
            )
            await graph.query("MATCH (p:ClaimReviewProbe) SET p.event_at = $then, p.raised_at = $then",
                              then=(T0 - timedelta(days=1)).isoformat())
            await ensure_calibrations(graph)
        [pairs] = await graph.query(
            "MATCH (p:ClaimReviewProbe) WHERE p.task = 'pair' AND p.status = 'pending' RETURN count(p) AS n",
        )
        assert pairs["n"] > 0, "control: the set holds pairs the code probes could wait behind"

        lease = await lease_claim_reviews(graph, project_id=PID, run_id="cal", limit=3, lease_for=LEASE,
                                          now=datetime.now(UTC), probes=True)

        assert lease.items, "nothing was leased"
        assert [i.task for i in lease.items] == ["code"] * len(lease.items), [
            (i.task, i.entry_fqn) for i in lease.items
        ]


class TestTheKnownAnswerIsTheEntrysNotTheLiveReviewers:
    """KC-2.30: «holds» comes from what an entry was written against. Keeping only the positions no
    verdict touched, and closing a probe once the live review set its entry aside, kept exactly the
    entries the reviewer had agreed with — the share of wrong marks could only read low."""

    async def test_an_entry_the_live_review_marked_is_still_asked_and_its_probe_still_answered(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)
        # The live review answered FRESH[0] «outdated» on main — wrongly: nothing it is about moved.
        await graph.query(
            "MATCH (:KnowledgeEntry {fqn: $k})-[:HAS_CLAIM]->(c:KnowledgeClaim) "
            "SET c.kind = 'code_description', c.outdated = 'true'",
            k=FRESH[0],
        )

        await build_calibration(graph, PID, now=datetime.now(UTC))
        drawn = await _code_probes(graph)
        lease = await lease_claim_reviews(graph, project_id=PID, run_id="cal", limit=50, lease_for=LEASE,
                                          now=datetime.now(UTC), probes=True)

        assert drawn[FRESH[0]]["kind"] == PROBE_CODE_HOLDS, "an entry the live review marked was left out"
        assert FRESH[0] in {i.entry_fqn for i in lease.items if i.task == "code"}, (
            "the probe of an entry the live review set aside was closed instead of asked"
        )
        [closed] = await graph.query(
            "MATCH (p:ClaimReviewProbe {entry_fqn: $k}) WHERE p.status = 'obsolete' RETURN count(p) AS n",
            k=FRESH[0],
        )
        assert closed["n"] == 0


@pytest.mark.requirement("R-KR-08")
class TestAnEntryKnownToHoldIsAskedAgainWithADiff:
    async def test_its_twin_is_a_live_change_in_form_and_names_the_commit_it_was_written_over(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)
        report = await build_calibration(graph, PID, now=datetime.now(UTC))

        plain, twins = await _code_probes(graph), await _code_probes(graph, PROBE_CODE_HOLDS_WITH_DIFF)

        holding = {e for e, p in plain.items() if p["kind"] == PROBE_CODE_HOLDS}
        assert set(twins) == holding, "every entry known to hold whose writer's commit is known has a twin"
        assert all(
            (p["reasons"], p["diff_before"], p["task"]) == ([REASON_CODE_CHANGED], "c-main", "code")
            for p in twins.values()
        ), "a twin reads as a live change of code, and names the commit its entry was written over"
        assert report.code_holds == len(holding), "a twin was counted as an entry asked without a diff"
        [cal] = await graph.query("MATCH (c:KnowledgeReviewCalibration) RETURN properties(c) AS c")
        assert (cal["c"]["drawn_code_holds_with_diff"], cal["c"]["shape"]) == (len(twins), CALIBRATION_SHAPE)

        lease = await lease_claim_reviews(graph, project_id=PID, run_id="cal", limit=50, lease_for=LEASE,
                                          now=datetime.now(UTC), probes=True)
        assert {i.entry_fqn: i.diff_before for i in lease.items if i.diff_before} == dict.fromkeys(twins, "c-main")

    async def test_at_most_the_first_twins_are_drawn(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _world(graph)
        monkeypatch.setattr(claim_review_calibration, "DIFF_TWINS_MAX", 2)

        await build_calibration(graph, PID, now=datetime.now(UTC))

        assert len(await _code_probes(graph, PROBE_CODE_HOLDS_WITH_DIFF)) == 2

    async def test_an_answer_given_with_no_diff_staged_is_not_counted_as_one_given_with_it(
        self, graph: Neo4jRepository,
    ) -> None:
        many = [_fqn(f"fresh-{i}") for i in range(30)]
        await _world(graph, fresh=many)
        await build_calibration(graph, PID, now=datetime.now(UTC))

        at = datetime.now(UTC)
        while True:
            lease = await lease_claim_reviews(graph, project_id=PID, run_id=f"cal-{at:%H%M%S%f}", limit=50,
                                              lease_for=LEASE, now=at, probes=True)
            if not lease.items:
                break
            await record_claim_review_outcomes(graph, project_id=PID, run_id=f"cal-{at:%H%M%S%f}", now=at,
                                               probes=True, outcomes=[
                ReviewOutcome(
                    request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED,
                    # A reviewer that marks whatever it is shown a diff for; one twin got no diff.
                    answer_json=_code(i.entry_fqn, "no" if i.diff_before else "yes") if i.task == "code"
                    else _pair(i.entry_fqn, i.other_entry_fqn),
                    answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=PROMPT,
                    diff_shown=bool(i.diff_before) and i.entry_fqn != many[0],
                )
                for i in lease.items
            ])
            at += timedelta(seconds=1)
        await settle_calibrations(graph)

        cal = (await calibration_standings(graph))[PID]
        assert (cal.code_holds, cal.code_wrong) == (33, 0)
        assert (cal.code_holds_with_diff, cal.code_wrong_with_diff, cal.diff_unshown) == (32, 32, 1)
        assert (cal.diff_pairs, cal.diff_pairs_split, cal.diff_pairs_hidden) == (32, 32, 0)
        assert (cal.judges_the_diff, cal.second_opinion_needed) == (True, None)


async def _answer_twins_apart(repo: Neo4jRepository, hidden: set[str], *, at: datetime) -> None:
    """A reviewer that, given a diff, stops seeing what was untrue before it: the entries in ``hidden``
    are marked when asked without the diff and pass with it — the live case of 2026-10-14."""
    while True:
        lease = await lease_claim_reviews(repo, project_id=PID, run_id=f"cal-{at:%H%M%S%f}", limit=50,
                                          lease_for=LEASE, now=at, probes=True)
        if not lease.items:
            return
        await record_claim_review_outcomes(repo, project_id=PID, run_id=f"cal-{at:%H%M%S%f}", now=at,
                                           probes=True, outcomes=[
            ReviewOutcome(
                request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED,
                answer_json=_code(i.entry_fqn, "no" if i.entry_fqn in hidden and not i.diff_before else "yes")
                if i.task == "code" else _pair(i.entry_fqn, i.other_entry_fqn),
                answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=PROMPT,
                diff_shown=bool(i.diff_before),
            )
            for i in lease.items
        ])
        at += timedelta(seconds=1)


@pytest.mark.requirement("R-KR-08")
class TestTheTwinsAreCountedBothWays:
    async def test_entries_the_diff_hid_are_found_though_nothing_was_marked_with_it(
        self, graph: Neo4jRepository,
    ) -> None:
        many = [_fqn(f"fresh-{i}") for i in range(30)]
        await _world(graph, fresh=many)
        await build_calibration(graph, PID, now=datetime.now(UTC))

        await _answer_twins_apart(graph, set(many[:11]), at=datetime.now(UTC))
        await settle_calibrations(graph)

        cal = (await calibration_standings(graph))[PID]
        assert cal.code_wrong_with_diff == 0, "nothing was marked with the diff — the old count read this as 0"
        assert (cal.diff_pairs, cal.diff_pairs_split, cal.diff_pairs_hidden) == (33, 0, 11)
        assert cal.diff_split_per_100 == pytest.approx(100 * 11 / 33)
        assert cal.judges_the_diff is True

    async def test_a_set_closed_by_an_older_score_is_scored_again_from_its_own_probes(
        self, graph: Neo4jRepository,
    ) -> None:
        many = [_fqn(f"fresh-{i}") for i in range(30)]
        await _world(graph, fresh=many)
        await build_calibration(graph, PID, now=datetime.now(UTC))
        await _answer_twins_apart(graph, set(many[:11]), at=datetime.now(UTC))
        await settle_calibrations(graph)
        # As every set closed before 2026-10-15 stands: one side of the split, no score form.
        await graph.query("MATCH (c:KnowledgeReviewCalibration) REMOVE c.diff_pairs_hidden, c.scored_form")
        before = (await calibration_standings(graph))[PID]
        assert (before.diff_pairs_hidden, before.judges_the_diff) == (None, None), "absent read as a zero"
        finished_at = before.finished_at

        await settle_calibrations(graph)

        after = (await calibration_standings(graph))[PID]
        assert (after.diff_pairs_hidden, after.judges_the_diff) == (11, True)
        assert after.finished_at == finished_at, "a score read again is not a new measurement"
        [row] = await graph.query("MATCH (c:KnowledgeReviewCalibration) RETURN c.scored_form AS form")
        assert row["form"] == SCORE_FORM

    async def test_a_set_whose_probes_moved_since_it_closed_keeps_the_score_it_closed_with(
        self, graph: Neo4jRepository,
    ) -> None:
        many = [_fqn(f"fresh-{i}") for i in range(30)]
        await _world(graph, fresh=many)
        await build_calibration(graph, PID, now=datetime.now(UTC))
        await _answer_twins_apart(graph, set(many[:11]), at=datetime.now(UTC))
        await settle_calibrations(graph)
        await graph.query("MATCH (c:KnowledgeReviewCalibration) REMOVE c.diff_pairs_hidden, c.scored_form")
        await graph.query(
            "MATCH (p:ClaimReviewProbe {status: 'answered'}) WITH p LIMIT 1 DETACH DELETE p",
        )

        await settle_calibrations(graph)

        cal = (await calibration_standings(graph))[PID]
        assert cal.diff_pairs_hidden is None, "a score written over answers it did not close with"
        [row] = await graph.query("MATCH (c:KnowledgeReviewCalibration) RETURN c.scored_form AS form")
        assert row["form"] is None


async def _measured(repo: Neo4jRepository, fresh: list[str]) -> None:
    """A finished set of the live reviewer, every probe answered «holds»."""
    await _world(repo, fresh=fresh)
    await build_calibration(repo, PID, now=datetime.now(UTC))
    await _answer_all(repo, {}, at=datetime.now(UTC))
    await settle_calibrations(repo)
    assert (await calibration_standings(repo))[PID].state == CALIBRATION_DONE


async def _sets(repo: Neo4jRepository) -> int:
    [row] = await repo.query("MATCH (c:KnowledgeReviewCalibration) WHERE c.state <> 'no_set' RETURN count(c) AS n")
    return int(row["n"])


async def _declarations(repo: Neo4jRepository) -> None:
    """Enough of the base's declarations for a fixture set: 70 functions with a parameter, and 35 classes
    of three methods each (the methods are functions too) — in product code, in one statement."""
    await repo.query(
        "UNWIND range(0, 69) AS i "
        "MERGE (f:Function {fqn: $pid + '::python_function/svc.f' + toString(i)}) "
        "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.name = 'f' + toString(i), "
        "    f.file_path = 'ai-council/svc.py', f.language = 'python', f.ast_fingerprint = 'fa' + toString(i), "
        "    f.signature = 'def f' + toString(i) + '(value: int, other: str) -> int'",
        pid=PID,
    )
    await repo.query(
        "UNWIND range(0, 34) AS i "
        "MERGE (c:Class {fqn: $pid + '::python_class/kls.C' + toString(i)}) "
        "SET c:Entity, c:BaseEntity, c.project_id = $pid, c.name = 'C' + toString(i), c.methods_count = '3', "
        "    c.file_path = 'ai-council/kls.py', c.language = 'python', c.ast_fingerprint = 'cb' + toString(i) "
        "WITH c, i UNWIND range(0, 2) AS j "
        "MERGE (m:Function {fqn: c.fqn + '.m' + toString(j)}) "
        "SET m:Entity, m:BaseEntity, m.project_id = $pid, m.name = 'm' + toString(j), m.start_line = toString(j), "
        "    m.file_path = 'ai-council/kls.py', m.language = 'python', m.ast_fingerprint = 'mc' + toString(i), "
        "    m.signature = 'def m' + toString(j) + '(self) -> None' "
        "MERGE (c)-[:HAS_METHOD]->(m)",
        pid=PID,
    )


class TestASetOfAnOlderFormAsksOnlyItsFixturesAndCarriesTheRest:
    """KC-2.36: a finished set counts for its reviewer — unless it is of an older form, when its
    fixtures are drawn and asked under the same reviewer and every other answer it gave is carried, so
    moving the instrument costs the fixtures and not the pairs and twins asked again (~280 tasks)."""

    async def test_the_new_set_asks_its_fixtures_and_carries_every_other_answer(
        self, graph: Neo4jRepository,
    ) -> None:
        await _measured(graph, FRESH)
        await _declarations(graph)
        await graph.query("MATCH (c:KnowledgeReviewCalibration) SET c.shape = ''")
        [old] = await graph.query(
            "MATCH (c:KnowledgeReviewCalibration) MATCH (p:ClaimReviewProbe {calibration_fqn: c.fqn}) "
            "WHERE p.status = 'answered' RETURN c.fqn AS fqn, count(p) AS answered",
        )
        day = day_start(datetime.now(UTC)).isoformat()
        [spent_before] = await graph.query(SPENT_CYPHER, pids=[PID], day=day)

        reports = await ensure_calibrations(graph)

        # The old set was answered today: an answer carried was not handed to the reviewer again, so it
        # does not spend the day's budget a second time.
        [spent_after] = await graph.query(SPENT_CYPHER, pids=[PID], day=day)
        assert spent_before["spent"] > 0, "control: the old set's answers were taken today"
        assert spent_after["spent"] == spent_before["spent"], "a carried answer spent the budget again"
        assert [r.built for r in reports] == [True], "the older form's set was kept"
        assert reports[0].carried == old["answered"] and reports[0].fixtures >= CODE_HOLDS_TO_DRAW
        [new] = await graph.query(
            "MATCH (c:KnowledgeReviewCalibration) WHERE c.fqn <> $old "
            "MATCH (p:ClaimReviewProbe {calibration_fqn: c.fqn}) "
            "RETURN c.carried_from AS carried_from, c.probes AS probes, "
            "       sum(CASE WHEN p.status = 'answered' THEN 1 ELSE 0 END) AS answered, "
            "       sum(CASE WHEN p.status = 'pending' AND p.kind STARTS WITH 'fixture_' "
            "                THEN 1 ELSE 0 END) AS asked, "
            "       sum(CASE WHEN p.status = 'pending' AND NOT p.kind STARTS WITH 'fixture_' "
            "                THEN 1 ELSE 0 END) AS again",
            old=old["fqn"],
        )
        assert new["carried_from"] == old["fqn"]
        assert new["answered"] == old["answered"], "an answer was not carried"
        assert new["again"] == 0, "an answered probe was asked again"
        assert new["asked"] == reports[0].fixtures and new["probes"] == new["answered"] + new["asked"]

    async def test_a_new_reviewer_s_set_carries_nothing(self, graph: Neo4jRepository) -> None:
        """An answer is the reviewer's who gave it: under another MODEL every probe is asked again
        (KR-18 carries across a prompt change only within the model the new set is measured for)."""
        await _measured(graph, FRESH)
        await _declarations(graph)
        await graph.query(
            "MATCH (r:ClaimReviewRequest {status: 'answered'}) "
            "SET r.first_answered_by = ['another-model'], r.answered_by = ['another-model']",
        )

        [report] = await ensure_calibrations(graph)

        [row] = await graph.query(
            "MATCH (p:ClaimReviewProbe) WHERE p.carried_from IS NOT NULL RETURN count(p) AS n",
        )
        assert report.built and report.fixtures > 0, "control: the new reviewer got a set"
        assert (report.carried, row["n"]) == (0, 0), "another reviewer's answers were carried"

    async def test_an_answer_about_a_text_that_changed_since_is_not_carried(self, graph: Neo4jRepository) -> None:
        await _measured(graph, FRESH)
        await _declarations(graph)
        await graph.query("MATCH (c:KnowledgeReviewCalibration) SET c.shape = ''")
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h-edited'", k=FRESH[0])

        [report] = await ensure_calibrations(graph)

        [row] = await graph.query(
            "MATCH (p:ClaimReviewProbe {entry_fqn: $k}) WHERE p.carried_from IS NOT NULL RETURN count(p) AS n",
            k=FRESH[0],
        )
        assert row["n"] == 0, "an answer about a text the entry no longer holds was carried"
        assert report.carried > 0, "control: the rest were carried"

    async def test_a_set_of_an_older_form_waits_while_the_base_holds_too_few_declarations(
        self, graph: Neo4jRepository,
    ) -> None:
        """An older form is no reason on its own: with no declaration to state, the new set could judge
        nothing either."""
        await _measured(graph, FRESH)
        await graph.query("MATCH (c:KnowledgeReviewCalibration) SET c.shape = ''")

        assert await ensure_calibrations(graph) == []
        assert await _sets(graph) == 1
        assert (await calibration_standings(graph))[PID].holds_pool == 0

    async def test_a_set_of_this_form_stands_even_unmeasured(self, graph: Neo4jRepository) -> None:
        """A set of this form whose fixtures came short is not drawn again every hour: its fixtures were
        drawn by this very rule, and a draw that came short would come short again."""
        await _declarations(graph)
        await _measured(graph, FRESH)

        assert await ensure_calibrations(graph) == []
        assert await ensure_calibrations(graph) == []
        assert await _sets(graph) == 1


@pytest.mark.requirement("R-KR-53")
class TestASetAPersonAsksForIsAnsweredNowOutsideTheBudget:
    """A measurement the owner approves and asks for now is work a person asked for, like the reviews
    of R-KR-53: its probes go past a spent daily budget and do not count against it. Before
    2026-10-14 a probe waited for the budget always, and an approved set of 282 probes sat behind a
    spent day."""

    async def test_its_probes_go_past_a_spent_budget_and_only_those_taken_before_the_ask_spend_it(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)
        await _live_reviewer(graph)  # the reviewer a measurement counts for; its one request spends 1
        await build_calibration(graph, PID, now=datetime.now(UTC))
        at = datetime.now(UTC)
        first = await lease_claim_reviews(graph, project_id=PID, run_id="a", limit=2, lease_for=LEASE, now=at,
                                          probes=True, daily_budget=3)
        assert len(first.items) == 2
        spent = await lease_claim_reviews(graph, project_id=PID, run_id="b", limit=50, lease_for=LEASE, now=at,
                                          probes=True, daily_budget=3)
        assert (spent.items, spent.budget_left) == ([], 0), "control: the budget holds a set nobody asked for"

        asked = await request_calibration(graph, project_id=PID, requested_by="owner", now=at)
        again = await request_calibration(graph, project_id=PID, requested_by="someone-else", now=at)
        lease = await lease_claim_reviews(graph, project_id=PID, run_id="c", limit=50, lease_for=LEASE,
                                          now=at + timedelta(seconds=1), probes=True, daily_budget=3)

        assert asked.calibration_fqn and asked.probes > 2
        assert (again.requested_by, again.requested_at) == ("owner", asked.requested_at), "the first asker stays"
        assert lease.items, "a set a person asked for waited for the budget"
        [spent_today] = await graph.query(SPENT_CYPHER, pids=[PID], day=day_start(at).isoformat())
        assert spent_today["spent"] == 3, (
            "what was taken after the ask counted against the budget, or what was taken before it stopped counting"
        )
        [due] = await due_calibration_probes(graph, limit=10, now=at + timedelta(hours=1))
        assert due.requested == due.due > 0

    async def test_a_project_with_no_running_set_has_nothing_to_ask_for(self, graph: Neo4jRepository) -> None:
        asked = await request_calibration(graph, project_id=PID, requested_by="owner", now=datetime.now(UTC))

        assert (asked.calibration_fqn, asked.probes) == ("", 0)


# --- judged requirement by requirement (KR-18) ---------------------------------------------------

FIXTURE_PATH = "repo/services/users.py"
FIXTURE_SIGNATURES = {
    "create_user": "def create_user(self, name: str, email: str) -> User",
    "delete_user": "def delete_user(self, user_id: int) -> None",
    "list_users": "def list_users(self, limit: int) -> list[User]",
    "rename_user": "def rename_user(self, user_id: int, name: str) -> None",
}


async def _fixtures_world(repo: Neo4jRepository) -> None:
    """A class of four methods with the signatures the analysis stores — what a fixture is drawn from
    (the spelling `draw_fixtures` reads: properties text, `methods_count` a string)."""
    await repo.upsert_node("Class", f"{PID}::python_class/users.UserService", {
        "project_id": PID, "name": "UserService", "file_path": FIXTURE_PATH, "ast_fingerprint": "a1",
        "methods_count": "4", "language": "python",
    })
    for n, (name, signature) in enumerate(FIXTURE_SIGNATURES.items()):
        fqn = f"{PID}::python_function/users.UserService.{name}"
        await repo.upsert_node("Function", fqn, {
            "project_id": PID, "name": name, "file_path": FIXTURE_PATH, "signature": signature,
            "language": "python", "ast_fingerprint": f"b{n}", "start_line": str(9 + n),
            "end_line": str(9 + n),
        })
        await repo.query(
            "MATCH (c:Class {fqn: $c}), (m:Function {fqn: $m}) MERGE (c)-[:HAS_METHOD]->(m)",
            c=f"{PID}::python_class/users.UserService", m=fqn,
        )


async def _probe_kinds(repo: Neo4jRepository, calibration_fqn: str) -> dict[str, str]:
    rows = await repo.query(
        "MATCH (p:ClaimReviewProbe {calibration_fqn: $f}) RETURN p.fqn AS fqn, p.kind AS kind",
        f=calibration_fqn,
    )
    return {str(row["fqn"]): str(row["kind"]) for row in rows}


async def _answer_live_under(repo: Neo4jRepository, prompt: str, *, at: datetime) -> None:
    """A live answer under ``prompt`` — the reviewer a measurement would count for after the change."""
    entry = _fqn(f"live-{prompt}")
    await _entry(repo, entry)
    await _raise(repo, PID, [RequestSpec(
        entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash=f"h-{prompt}",
        code_signature="", reasons=(REASON_CODE_CHANGED,), not_before=at.isoformat(),
    )], at.isoformat())
    lease = await lease_claim_reviews(
        repo, project_id=PID, run_id=f"live-{prompt}", limit=5, lease_for=LEASE, now=at,
    )
    await record_claim_review_outcomes(repo, project_id=PID, run_id=f"live-{prompt}", now=at, outcomes=[
        ReviewOutcome(
            request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED, answer_json=_code(i.entry_fqn, "yes"),
            answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=prompt,
        )
        for i in lease.items
    ])


class TestARequirementIsJudgedOnItsOwn:
    """A set is judged requirement by requirement (KR-18): the fixtures' numbers are read and written
    while the pairs still wait, and the set itself stays running until its last probe closes."""

    async def test_fixtures_closed_while_pairs_still_wait_are_scored_and_the_set_stays_running(
        self, graph: Neo4jRepository,
    ) -> None:
        await _world(graph)
        await _fixtures_world(graph)
        report = await build_calibration(graph, PID, now=datetime.now(UTC))
        kinds = await _probe_kinds(graph, report.calibration_fqn)
        at = datetime.now(UTC)
        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="fixtures-only", limit=1_000, lease_for=LEASE, now=at,
            probes=True,
        )
        chosen = [i for i in lease.items if kinds[str(i.request_fqn)] in FIXTURE_PROBE_KINDS]
        assert chosen, "control: the set drew fixtures"
        await record_claim_review_outcomes(
            graph, project_id=PID, run_id="fixtures-only", now=at, probes=True,
            outcomes=[
                ReviewOutcome(
                    request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED,
                    answer_json=_code(
                        i.entry_fqn,
                        "no" if kinds[str(i.request_fqn)] == PROBE_FIXTURE_OUTDATED else "yes",
                    ),
                    answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=PROMPT,
                    tier=tier_of(i.task), reviewed_hash=i.current_hash,
                )
                for i in chosen
            ],
        )

        assert await settle_calibrations(graph, now=at + timedelta(minutes=1)) == []
        [row] = await graph.query(
            "MATCH (c:KnowledgeReviewCalibration {fqn: $f}) RETURN properties(c) AS c",
            f=report.calibration_fqn,
        )
        cal = row["c"]

        assert cal["state"] == CALIBRATION_RUNNING, "the set closed before its pairs were answered"
        assert {"fixtures", "grown"} <= set(cal["judged_requirements"])
        assert cal["fixture_holds"] > 0 and cal["fixture_outdated"] > 0
        assert not cal.get("replaced"), "the pairs' numbers were written before their probes closed"


class TestAChangedPromptPartReasksOnlyWhatItAnswered:
    """A prompt part moved (KR-18): the new set reuses the old set's questions and carries every answer
    whose own parts did not move; only the moved part's answers are asked again. Each probe is answered
    on the tier the route names for its kind (KR-65): a code probe by the agent, a pair by the short call."""

    @pytest.mark.parametrize(("moved_part", "moved_tier"), [
        pytest.param(PROMPT_PART_AGENT, TIER_AGENT, id="the-agent-s-part-moved"),
        # KR-65: a code answer is the agent's prompt alone, so a moved pair part leaves it standing — the
        # record that named the short call's code part too made it cross every pair change.
        pytest.param(PROMPT_PART_SHORT_PAIR, TIER_SHORT, id="the-pair-part-moved"),
    ])
    async def test_a_moved_part_reasks_what_its_tier_answered_and_carries_the_other_tier(
        self, graph: Neo4jRepository, moved_part: str, moved_tier: str,
    ) -> None:
        await _world(graph)
        await _fixtures_world(graph)
        old = await build_calibration(graph, PID, now=datetime.now(UTC))
        kinds = await _probe_kinds(graph, old.calibration_fqn)
        at = datetime.now(UTC)
        asked_of: dict[str, int] = {TIER_SHORT: 0, TIER_AGENT: 0}
        kinds_of: dict[str, set[str]] = {TIER_SHORT: set(), TIER_AGENT: set()}
        round_number = 0
        while True:
            lease = await lease_claim_reviews(
                graph, project_id=PID, run_id=f"old-set-{round_number}", limit=100, lease_for=LEASE,
                now=at, probes=True,
            )
            if not lease.items:
                break
            for i in lease.items:
                asked_of[tier_of(i.task)] += 1
                kinds_of[tier_of(i.task)].add(kinds[str(i.request_fqn)])
            await record_claim_review_outcomes(
                graph, project_id=PID, run_id=f"old-set-{round_number}", now=at, probes=True,
                outcomes=[
                    ReviewOutcome(
                        request_fqn=i.request_fqn, kind=OUTCOME_ANSWERED,
                        answer_json=_code(i.entry_fqn, "yes") if i.task == "code"
                        else _pair(i.entry_fqn, i.other_entry_fqn),
                        answered_by=(MODEL,), first_answered_by=(MODEL,), prompt_identity=PROMPT,
                        tier=tier_of(i.task),
                        reviewed_hash=i.current_hash, other_reviewed_hash=i.other_entry_hash,
                    )
                    for i in lease.items
                ],
            )
            at += timedelta(seconds=1)
            round_number += 1
        assert all(asked_of.values()), ("control: the set drew both code probes and pairs", asked_of)
        assert not kinds_of[TIER_SHORT] & kinds_of[TIER_AGENT], kinds_of
        assert await settle_calibrations(graph, now=at + timedelta(minutes=1)) == [old.calibration_fqn]
        # Say the set was drawn with an older form of one part: the probes that part answered are the
        # ones its movement touched, and nothing else is.
        parts = dict(knowledge_review_prompt_parts())
        parts[moved_part] += "-moved"
        await graph.query(
            "MATCH (c:KnowledgeReviewCalibration {fqn: $f}) SET c.prompt_parts = $p",
            f=old.calibration_fqn, p=json.dumps(parts, sort_keys=True),
        )
        await _answer_live_under(graph, PROMPT + "-next", at=at + timedelta(minutes=2))

        reports = await ensure_calibrations(graph, now=at + timedelta(minutes=3))
        [new] = [r for r in reports if r.built and r.calibration_fqn != old.calibration_fqn]
        pending = await graph.query(
            "MATCH (p:ClaimReviewProbe {calibration_fqn: $f}) WHERE p.status = 'pending' "
            "RETURN p.kind AS kind, count(*) AS n", f=new.calibration_fqn,
        )
        carried = await graph.query(
            "MATCH (p:ClaimReviewProbe {calibration_fqn: $f}) WHERE p.carried_from IS NOT NULL "
            "RETURN p.kind AS kind, count(*) AS n", f=new.calibration_fqn,
        )

        other = TIER_AGENT if moved_tier == TIER_SHORT else TIER_SHORT
        assert {str(row["kind"]) for row in pending} == kinds_of[moved_tier]
        assert sum(int(row["n"]) for row in pending) == asked_of[moved_tier], (
            "the moved part's answers are the ones asked again"
        )
        assert {str(row["kind"]) for row in carried} == kinds_of[other], "the other tier's answers carry"
        assert new.carried == sum(int(row["n"]) for row in carried) == asked_of[other]
