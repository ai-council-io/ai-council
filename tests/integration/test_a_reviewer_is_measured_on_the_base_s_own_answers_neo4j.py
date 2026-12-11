"""The knowledge reviewer is measured on the base's own answers (ADR-195, KC-2.6, KC-2.19, R-KR-20).

Pinned against a real Neo4j, through the real writers — a supersession declared by its writer, a
verdict cached by the judge's, live requests raised by the sweep's — and the real queue:

* the set is PAIRS (KC-2.19), each asking about its newer entry as a live pair task does: a declared
  replacement asks the replacement about the one it replaced, or the replaced one — edited later —
  about its replacement; an acquittal asks the later edit about the other; nothing the base cannot vouch for — a
  declaration whose replaced side changed since, an acquittal over bodies that changed since;
* a probe is leased and recorded exactly as a request is, and the live queue never sees one;
* a calibration closes with its numbers once no probe waits, and the numbers say what the answers
  said — the replacement named, an acquitted pair called replaced;
* a probe of the withdrawn open review (one entry, no task) is closed with its cause, never answered;
* where a project stands, beside the reviewer answering its live queue now;
* one measurement per reviewer: drawn when the live reviewer has none, not again while one runs or
  speaks for it, drawn anew when the reviewer changes; a project with nothing to measure says so once.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_review_calibration import (
    CALIBRATION_MAX_PROBES,
    NO_LINE_REASON,
    PROBE_REPLACED,
    PROBE_UNREPLACED_JUDGED,
    UNNAMED_REVIEWER_REASON,
    DueCalibration,
    attach_calibrations,
    build_calibration,
    calibration_standings,
    due_calibration_probes,
    ensure_calibrations,
    project_calibrations,
    settle_calibrations,
)
from graph_service.domain.claim_review_queue import (
    CALIBRATION_DONE,
    CALIBRATION_NO_SET,
    CALIBRATION_RUNNING,
    OUTCOME_ANSWERED,
    ReviewOutcome,
    due_claim_review_projects,
    knowledge_review_health,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import (
    CAUSE_OPEN_FORM_PROBE,
    REASON_CODE_CHANGED,
    REASON_SIMILAR_ENTRY,
    RequestSpec,
    _raise,
)
from graph_service.domain.curation_retirement import retire_curation_records
from graph_service.domain.supersessions import declare_supersession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.judge_records import JudgedPair, plant_verdicts

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-20")]

PID = "88888888-8888-8888-8888-888888888888"
BARE = "99999999-9999-9999-9999-999999999999"
REPO = "66666666-6666-6666-6666-666666666666"
MAIN = f"{PID}::branch/{REPO}/main"
BARE_MAIN = f"{BARE}::branch/{REPO}/main"
T0 = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)
LEASE = timedelta(minutes=30)


def _fqn(name: str, project: str = PID) -> str:
    return f"{project}::knowledge/note/{name}"


STALE, NEWER = _fqn("ttl-hour"), _fqn("ttl-day")
EDITED, ITS_NEWER = _fqn("edited-after-declaring"), _fqn("its-replacement")
LEFT, RIGHT = _fqn("cache-ttl"), _fqn("queue-ttl")
REJUDGED, OTHER = _fqn("changed-after-acquittal"), _fqn("unrelated")
LIVE = _fqn("live-entry")


async def _entry(repo: Neo4jRepository, fqn: str, *, project: str = PID, **props: Any) -> None:  # noqa: ANN401
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": project, "title": f"title of {fqn.rsplit('/', 1)[-1]}", "type": "note",
        "content": "x", "content_hash": f"h-{fqn.rsplit('/', 1)[-1]}", **props,
    })


async def _requests(repo: Neo4jRepository, project: str, line: str, *entries: str) -> None:
    specs = [
        RequestSpec(entry_fqn=e, line_fqn=line, incarnation="1", entry_hash=f"h-{e.rsplit('/', 1)[-1]}",
                    code_signature="", reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat())
        for e in entries
    ]
    await _raise(repo, project, specs, T0.isoformat())


async def _written(repo: Neo4jRepository, hours: dict[str, int]) -> None:
    """Each entry last edited ``hours`` from T0 — set after its node is written, which stamps now."""
    for fqn, offset in hours.items():
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.updated_at = datetime($at)",
            f=fqn, at=(T0 + timedelta(hours=offset)).isoformat(),
        )


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """A base that declares two supersessions, acquits two pairs, and holds one fresh entry."""
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            for project in (PID, BARE):
                await upsert_branch(
                    repo, project_id=project, repo_id=REPO, name="main", is_default=True,
                    is_base=True, tip_sha="c-main",
                )
            for fqn in (STALE, NEWER, EDITED, ITS_NEWER, LEFT, RIGHT, REJUDGED, OTHER, LIVE):
                await _entry(repo, fqn)
            await declare_supersession(repo, PID, STALE, NEWER, "the TTL moved to a day", T0.isoformat())
            await declare_supersession(repo, PID, EDITED, ITS_NEWER, "replaced", T0.isoformat())
            await repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content_hash = 'h-edited-later'", f=EDITED,
            )
            # The judge's cache as installations hold it, kept by the product's own retirement.
            await plant_verdicts(repo, PID, [
                JudgedPair(a, f"h-{a.rsplit('/', 1)[-1]}", b, hash_b)
                for a, b, hash_b in ((LEFT, RIGHT, "h-queue-ttl"), (REJUDGED, OTHER, "h-before-the-edit"))
            ], T0.isoformat())
            await retire_curation_records(repo)
            await _requests(
                repo, PID, MAIN, STALE, NEWER, EDITED, ITS_NEWER, LEFT, RIGHT, REJUDGED, OTHER, LIVE,
            )
            await _entry(repo, _fqn("bare", BARE), project=BARE)
            await _requests(repo, BARE, BARE_MAIN, _fqn("bare", BARE))
            # Each pair's newer entry is the one its probe asks about: the replacement, and LEFT.
            await _written(repo, {STALE: -2, NEWER: -1, RIGHT: -2, LEFT: -1})
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _answer(entry: str) -> str:
    """A code task's verdict as the run stores it — the live queue's answers."""
    return json.dumps({
        "form": "code", "entry_fqn": entry, "other_entry_fqn": "", "task": "1", "outcome": "reviewed",
        "reason": "", "kind": "decision", "still_holds": "not_checkable", "divergence": "",
        "relation": "", "what": "", "grounds": [{"source": "entry", "ref": "", "quote": "q"}],
        "checked_symbols": [],
    })


def _pair(entry: str, other: str, relation: str = "alongside") -> str:
    """A pair task's verdict as the run stores it — a probe's answer."""
    return json.dumps({
        "form": "pair", "entry_fqn": entry, "other_entry_fqn": other, "task": "1",
        "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "", "divergence": "",
        "relation": relation, "what": "" if relation == "alongside" else "w",
        "grounds": [{"source": "other_entry", "ref": "", "quote": "q"}], "checked_symbols": [],
    })


async def _answer_live(
    repo: Neo4jRepository, *, model: str = "claude-sonnet-5", prompt: str = "kr-live-prompt",
    at: datetime = T0 + timedelta(hours=1), entry: str = LIVE,
) -> None:
    """The live queue answers the request of ``entry`` — the reviewer a measurement has to be."""
    lease = await lease_claim_reviews(repo, project_id=PID, run_id=f"live-{prompt}", limit=20,
                                      lease_for=LEASE, now=at)
    item = next(i for i in lease.items if i.entry_fqn == entry)
    await record_claim_review_outcomes(repo, project_id=PID, run_id=f"live-{prompt}", now=at, outcomes=[
        ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED, answer_json=_answer(entry),
            answered_by=(model,), first_answered_by=(model,), prompt_identity=prompt,
        ),
    ])


async def _answer_every_probe(
    repo: Neo4jRepository, answers: dict[str, str], *, at: datetime = T0 + timedelta(hours=2),
    model: str = "claude-sonnet-5", prompt: str = "kr-live-prompt",
) -> None:
    lease = await lease_claim_reviews(repo, project_id=PID, run_id="calibration", limit=50,
                                      lease_for=LEASE, now=at, probes=True)
    await record_claim_review_outcomes(repo, project_id=PID, run_id="calibration", now=at, probes=True,
                                       outcomes=[
        ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED,
            answer_json=_pair(item.entry_fqn, item.other_entry_fqn, answers.get(item.entry_fqn, "alongside")),
            answered_by=(model,), first_answered_by=(model,), prompt_identity=prompt,
        )
        for item in lease.items
    ])


async def _probes(repo: Neo4jRepository) -> dict[str, dict[str, Any]]:
    rows = await repo.query("MATCH (p:ClaimReviewProbe) RETURN properties(p) AS p")
    return {row["p"]["entry_fqn"]: dict(row["p"]) for row in rows}


# --- the set ------------------------------------------------------------------------------------


async def test_the_set_is_what_the_base_declares_and_acquits_and_nothing_it_cannot_vouch_for(
    graph: Neo4jRepository,
) -> None:
    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=1))
    probes = await _probes(graph)

    assert report.built and (report.replaced, report.judged) == (1, 1)
    assert {e: (p["kind"], p["task"], p["other_entry_fqn"]) for e, p in probes.items()} == {
        NEWER: (PROBE_REPLACED, "pair", STALE),
        LEFT: (PROBE_UNREPLACED_JUDGED, "pair", RIGHT),
    }, "the replacement is asked about what it replaced; an acquitted pair, one about the other"
    assert probes[NEWER]["expected"] == ["supersedes knowledge/note/ttl-hour"]
    assert probes[LEFT]["partners"] == [RIGHT]
    for absent in (STALE, EDITED, ITS_NEWER, REJUDGED, OTHER):
        assert absent not in probes, f"{absent} is asked about, though no pair the base vouches for starts there"
    assert all(p["line_fqn"] == MAIN and p["reasons"] == [REASON_SIMILAR_ENTRY] for p in probes.values())


@pytest.mark.requirement("R-KR-50")
async def test_a_probe_asks_about_the_newer_of_its_two_entries_as_a_live_pair_task_does(
    graph: Neo4jRepository,
) -> None:
    """The reviewer is told the entry asked about is the newer one (`knowledge_review._pair_block`),
    of a probe as of a live task — a probe that cannot be told from one. The replaced entry edited
    after its replacement (its text unchanged, so the declaration still vouches for it) is the one
    asked about, and the right answer is then «replaced_by»; an acquitted pair asks about its later
    edit. 2026-10-15: on the closed ai_council set 65 of 133 acquitted pairs asked about the older."""
    await _written(graph, {STALE: 2, NEWER: 1, RIGHT: 2, LEFT: 1})

    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=3))
    probes = await _probes(graph)

    assert {e: (p["kind"], p["other_entry_fqn"]) for e, p in probes.items()} == {
        STALE: (PROBE_REPLACED, NEWER),
        RIGHT: (PROBE_UNREPLACED_JUDGED, LEFT),
    }
    assert (probes[STALE]["expected"], probes[STALE]["partners"]) == (
        ["superseded_by knowledge/note/ttl-day"], [NEWER],
    )
    assert probes[RIGHT]["partners"] == [LEFT]

    await _answer_every_probe(graph, {STALE: "replaced_by"}, at=T0 + timedelta(hours=4))
    await settle_calibrations(graph, now=T0 + timedelta(hours=5))
    [row] = await graph.query(
        "MATCH (c:KnowledgeReviewCalibration {fqn: $f}) RETURN properties(c) AS c", f=report.calibration_fqn,
    )
    assert (row["c"]["named"], row["c"]["named_other"], row["c"]["claimed"]) == (1, 0, 0), (
        "«replaced_by» from the replaced side names the replacement"
    )


async def test_a_set_never_outgrows_its_cap_and_keeps_the_replaced_entries(
    graph: Neo4jRepository,
) -> None:
    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=1), max_probes=1)

    assert report.probes == 1 and report.replaced == 1
    assert CALIBRATION_MAX_PROBES >= 1000


# --- the queue ----------------------------------------------------------------------------------


async def test_a_probe_is_leased_like_a_request_and_the_live_queue_never_sees_one(
    graph: Neo4jRepository,
) -> None:
    await build_calibration(graph, PID, now=T0 + timedelta(hours=1))
    at = T0 + timedelta(hours=2)

    probes = await lease_claim_reviews(graph, project_id=PID, run_id="calibration", limit=50,
                                       lease_for=LEASE, now=at, probes=True)
    live = await lease_claim_reviews(graph, project_id=PID, run_id="live", limit=50,
                                     lease_for=LEASE, now=at)

    assert all("claim-review-probe/" in i.request_fqn for i in probes.items) and len(probes.items) == 2
    assert {(i.task, i.entry_fqn, i.other_entry_fqn) for i in probes.items} == {
        ("pair", NEWER, STALE), ("pair", LEFT, RIGHT),
    }
    assert not any("claim-review-probe/" in i.request_fqn for i in live.items)
    assert len(live.items) == 9
    assert {d.project_id for d in await due_claim_review_projects(graph, limit=10, now=at)} == {BARE}
    assert await due_calibration_probes(graph, limit=10, now=at) == []


async def test_due_probes_name_their_calibration_for_the_dispatch(graph: Neo4jRepository) -> None:
    await _answer_live(graph)
    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=1))

    assert await due_calibration_probes(graph, limit=10, now=T0 + timedelta(hours=2)) == [
        DueCalibration(PID, report.calibration_fqn, 2),
    ]


async def test_a_set_waits_while_the_reviewer_does_not_name_its_prompt(graph: Neo4jRepository) -> None:
    """A measurement of an unnamed reviewer could never count, so its probes are not dispatched — and
    the project says why — until the reviewer answering it names its prompt."""
    await _answer_live(graph, prompt="")
    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=1))

    assert await due_calibration_probes(graph, limit=10, now=T0 + timedelta(hours=2)) == []
    [health] = [h for h in await attach_calibrations(
        graph, await knowledge_review_health(graph, now=T0 + timedelta(hours=2)),
        now=T0 + timedelta(hours=2),
    ) if h.project_id == PID]
    assert health.calibration is not None
    assert (health.calibration.state, health.calibration.reason) == (
        CALIBRATION_RUNNING, UNNAMED_REVIEWER_REASON,
    )

    await _answer_live(graph, prompt="kr-live-prompt", at=T0 + timedelta(hours=3), entry=OTHER)

    assert await due_calibration_probes(graph, limit=10, now=T0 + timedelta(hours=3)) == [
        DueCalibration(PID, report.calibration_fqn, 2),
    ]


# --- the score ----------------------------------------------------------------------------------


async def test_a_calibration_closes_with_what_the_answers_said(graph: Neo4jRepository) -> None:
    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=1))
    assert await settle_calibrations(graph, now=T0 + timedelta(hours=1)) == []
    await _answer_every_probe(graph, {
        NEWER: "replaces",                                              # named
        LEFT: "replaced_by",                                            # called replaced: the partner
    })

    closed = await settle_calibrations(graph, now=T0 + timedelta(hours=3))
    [row] = await graph.query(
        "MATCH (c:KnowledgeReviewCalibration {fqn: $f}) RETURN properties(c) AS c", f=report.calibration_fqn,
    )
    cal = row["c"]

    assert closed == [report.calibration_fqn]
    assert cal["state"] == CALIBRATION_DONE
    assert (cal["replaced"], cal["named"], cal["named_other"]) == (1, 1, 0)
    assert (cal["unreplaced"], cal["claimed"], cal["claimed_partner"]) == (1, 1, 1)
    assert (cal["other_hiding"], cal["unanswered"]) == (0, 0)
    assert (cal["prompt_identity"], cal["model"]) == ("kr-live-prompt", "claude-sonnet-5")
    assert 0 < cal["tpr_lower"] < 0.5 and cal["fpr_upper"] == 1.0
    assert 0 <= cal["precision_lower"] < 0.95


async def test_a_probe_of_the_withdrawn_open_review_is_closed_with_its_cause(graph: Neo4jRepository) -> None:
    """A probe drawn before KC-2.19 asked one entry whether everything it says is true; it is
    closed, never handed to the reviewer, and the calibration it belonged to can close."""
    report = await build_calibration(graph, PID, now=T0 + timedelta(hours=1))
    await graph.query(
        "MATCH (p:ClaimReviewProbe {entry_fqn: $e}) REMOVE p.task, p.other_entry_fqn", e=LEFT,
    )

    await settle_calibrations(graph, now=T0 + timedelta(hours=1))
    lease = await lease_claim_reviews(graph, project_id=PID, run_id="calibration", limit=50,
                                      lease_for=LEASE, now=T0 + timedelta(hours=2), probes=True)

    assert [i.entry_fqn for i in lease.items] == [NEWER]
    [closed] = await graph.query(
        "MATCH (p:ClaimReviewProbe {entry_fqn: $e}) RETURN p.status AS status, p.cause AS cause", e=LEFT,
    )
    assert (closed["status"], closed["cause"]) == ("obsolete", CAUSE_OPEN_FORM_PROBE)
    del report


# --- where it stands ------------------------------------------------------------------------------


async def test_a_project_stands_with_its_measurement_beside_the_reviewer_answering_now(
    graph: Neo4jRepository,
) -> None:
    await _answer_live(graph)
    await build_calibration(graph, PID, now=T0 + timedelta(hours=1))
    [health] = [h for h in await attach_calibrations(
        graph, await knowledge_review_health(graph, now=T0 + timedelta(hours=2)),
        now=T0 + timedelta(hours=2),
    ) if h.project_id == PID]

    assert health.calibration is not None and health.calibration.state == CALIBRATION_RUNNING
    assert (health.calibration.probes, health.calibration.answered) == (2, 0)

    await _answer_every_probe(graph, {NEWER: "replaces"})
    await settle_calibrations(graph, now=T0 + timedelta(hours=3))
    [health] = [h for h in await attach_calibrations(
        graph, await knowledge_review_health(graph, now=T0 + timedelta(hours=3)),
        now=T0 + timedelta(hours=3),
    ) if h.project_id == PID]

    assert health.calibration is not None and health.calibration.state == CALIBRATION_DONE
    assert health.calibration.measures_the_live_reviewer
    assert (health.calibration.replaced, health.calibration.named) == (1, 1)


async def test_a_measurement_of_another_reviewer_does_not_speak_for_the_one_answering_now(
    graph: Neo4jRepository,
) -> None:
    await build_calibration(graph, PID, now=T0 + timedelta(hours=1))
    await _answer_every_probe(graph, {}, prompt="kr-older-prompt")
    await settle_calibrations(graph, now=T0 + timedelta(hours=3))
    await _answer_live(graph, prompt="kr-newer-prompt", at=T0 + timedelta(hours=4))

    [health] = [h for h in await attach_calibrations(
        graph, await knowledge_review_health(graph, now=T0 + timedelta(hours=5)),
        now=T0 + timedelta(hours=5),
    ) if h.project_id == PID]

    assert health.calibration is not None
    assert not health.calibration.measures_the_live_reviewer
    assert (health.calibration.prompt_identity, health.calibration.live_prompt_identity) == (
        "kr-older-prompt", "kr-newer-prompt",
    )


# --- one per reviewer -----------------------------------------------------------------------------


async def test_one_measurement_per_reviewer(graph: Neo4jRepository) -> None:
    await _answer_live(graph)
    first = await ensure_calibrations(graph, now=T0 + timedelta(hours=1, minutes=5))
    again = await ensure_calibrations(graph, now=T0 + timedelta(hours=1, minutes=10))

    assert [r.project_id for r in first if r.built] == [PID]
    assert [r.project_id for r in again if r.built] == []

    await _answer_every_probe(graph, {})
    await settle_calibrations(graph, now=T0 + timedelta(hours=3))
    assert [r for r in await ensure_calibrations(graph, now=T0 + timedelta(hours=3)) if r.built] == []

    await _answer_live(graph, prompt="kr-newer-prompt", at=T0 + timedelta(hours=4), entry=OTHER)
    [rebuilt] = [r for r in await ensure_calibrations(graph, now=T0 + timedelta(hours=4)) if r.built]
    assert rebuilt.project_id == PID


async def test_a_project_with_nothing_to_measure_says_why_once(graph: Neo4jRepository) -> None:
    for at in (T0 + timedelta(hours=1), T0 + timedelta(hours=2)):
        report = await build_calibration(graph, BARE, now=at)
        assert not report.built and "declares no supersession" in report.reason

    standings = await calibration_standings(graph)
    rows = await graph.query(
        "MATCH (c:KnowledgeReviewCalibration {project_id: $p}) RETURN count(c) AS n", p=BARE,
    )
    assert rows[0]["n"] == 1
    assert standings[BARE].state == CALIBRATION_NO_SET


async def test_a_set_with_no_line_to_review_on_says_so_where_the_panel_reads(graph: Neo4jRepository) -> None:
    """A declared replacement nobody raised for review has no line: the record names that, not «none»."""
    lineless = "77777777-7777-7777-7777-777777777777"
    old, new = _fqn("old-ttl", lineless), _fqn("new-ttl", lineless)
    for fqn in (old, new):
        await _entry(graph, fqn, project=lineless)
    await declare_supersession(graph, lineless, old, new, "the TTL moved", T0.isoformat())

    report = await build_calibration(graph, lineless, now=T0 + timedelta(hours=1))

    assert not report.built and report.reason == NO_LINE_REASON
    standing = (await calibration_standings(graph))[lineless]
    assert (standing.state, standing.reason) == (CALIBRATION_NO_SET, NO_LINE_REASON)


async def test_an_entry_review_never_asked_about_is_probed_on_the_line_it_is_anchored_on(
    graph: Neo4jRepository,
) -> None:
    """The old base has no request (KC-3.1): its probe takes the live line the entry is anchored on,
    the default branch before another — the line the sweep would ask about it on."""
    old_base = "55555555-5555-5555-5555-555555555555"
    main, feature = f"{old_base}::branch/{REPO}/main", f"{old_base}::branch/{REPO}/feature"
    for name, default in (("feature", False), ("main", True)):
        await upsert_branch(
            graph, project_id=old_base, repo_id=REPO, name=name, is_default=default, is_base=default,
            tip_sha=f"c-{name}",
        )
    old, new = _fqn("old-ttl", old_base), _fqn("new-ttl", old_base)
    for fqn in (old, new):
        await _entry(graph, fqn, project=old_base)
        for line in (feature, main):
            await graph.query(
                "MATCH (k:KnowledgeEntry {fqn: $k}), (b:Branch {fqn: $b}) "
                "MERGE (k)-[:ANCHORED_IN {anchor_state: 'anchored', incarnation: '1'}]->(b)",
                k=fqn, b=line,
            )
    await declare_supersession(graph, old_base, old, new, "the TTL moved", T0.isoformat())

    report = await build_calibration(graph, old_base, now=T0 + timedelta(hours=1))

    assert report.built, report.reason
    rows = await graph.query(
        "MATCH (p:ClaimReviewProbe {project_id: $p}) RETURN p.entry_fqn AS entry, p.line_fqn AS line",
        p=old_base,
    )
    assert {row["entry"]: row["line"] for row in rows} == {new: main}, (
        "one pair task: the replacement asked about the entry it replaced"
    )


@pytest.mark.requirement("R-KR-39")
async def test_each_reviewer_keeps_its_own_latest_measurement(graph: Neo4jRepository) -> None:
    """A measurement counts for its prompt and model only: two reviewers keep two measurements, and a
    reviewer measured twice keeps the newer one."""
    await _answer_live(graph)
    rounds = (
        (T0 + timedelta(hours=1), "claude-sonnet-5"),
        (T0 + timedelta(hours=4), "claude-opus-5-5"),
        (T0 + timedelta(hours=7), "claude-sonnet-5"),
    )
    for at, model in rounds:
        await build_calibration(graph, PID, now=at)
        await _answer_every_probe(graph, {}, at=at + timedelta(hours=1), model=model)
        await settle_calibrations(graph, now=at + timedelta(hours=2))
    await _answer_live(graph, model="claude-opus-5-5", at=T0 + timedelta(hours=10), entry=OTHER)

    measured, live = await project_calibrations(graph, PID, now=T0 + timedelta(hours=11))

    assert [(m.model, m.prompt_identity, m.state) for m in measured] == [
        ("claude-sonnet-5", "kr-live-prompt", CALIBRATION_DONE),
        ("claude-opus-5-5", "kr-live-prompt", CALIBRATION_DONE),
    ]
    assert measured[0].finished_at == (T0 + timedelta(hours=9)).isoformat(), "the newer sonnet stands"
    assert (live.model, live.prompt_identity) == ("claude-opus-5-5", "kr-live-prompt")
    assert (await project_calibrations(graph, BARE, now=T0 + timedelta(hours=11)))[0] == []
