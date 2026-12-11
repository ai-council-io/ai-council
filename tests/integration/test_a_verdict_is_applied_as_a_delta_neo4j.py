"""Applying knowledge-review verdicts as marks on a real Neo4j (ADR-195 §6, KC-2.7, KC-2.19).

Every verdict here travels the producer's own road — raised by the sweep's writer (a code task) or
by `raise_pair_reviews` (a pair task), leased, recorded by `record_claim_review_outcomes` — so the
applier reads the request the way the queue writes it, not a shape typed in the test.

WHAT TURNS THESE RED: an application that cannot be undone back to what was; a verdict applied over
an entry its author edited while it was being reviewed; an entry's own text touched by a verdict; a
verdict the run held applied on its own, or a verdict nobody held waiting for a person; an older
verdict applied over a newer one; a verdict applied over a position that changed after it was read;
a read-back that differs from the write left without an alarm; a pair verdict that does not reach
the reader as «replaced by» or «disputes»; a code and a pair verdict about one entry refusing each
other; a verdict of the withdrawn open review applied; a verdict's code read on a commit the line
has left; what a code verdict read (KR-10) missing from its position, or dropped by a pair verdict.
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
from graph_service.domain import claim_application
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_application import (
    APPLICATION_APPLIED,
    APPLICATION_HELD,
    APPLICATION_MISMATCHED,
    APPLICATION_REFUSED,
    APPLICATION_STALE,
    APPLICATION_SUPERSEDED,
    APPLICATION_UNDONE,
    CAUSE_OPEN_FORM,
    apply_answered_reviews,
    capture_code_checks,
    undo_application,
)
from graph_service.domain.claim_journal import JOURNAL_OP_HELD, list_claim_deltas
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import (
    REASON_CODE_CHANGED,
    PairSpec,
    RequestSpec,
    _raise,
    raise_pair_reviews,
    request_fqn,
)
from graph_service.domain.claims import (
    READ_BACK_CYPHER,
    UNKNOWN_FINGERPRINT,
    Ground,
    ReaderClaim,
    claims_for_reader,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "88888888-8888-8888-8888-888888888888"
REPO = "99999999-9999-9999-9999-999999999999"
MAIN = f"{PID}::branch/{REPO}/main"
T0 = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)
WRITTEN = "2026-09-29T00:00:00+00:00"
COMMITTED = "2026-10-01T05:00:00+00:00"

pytestmark = [
    pytest.mark.integration, pytest.mark.asyncio,
    pytest.mark.requirement("R-KR-21", "R-KR-22", "R-KR-23", "R-KR-24", "R-KR-25", "R-KR-27", "R-KR-48"),
]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Line ``main`` at commit ``c-main``; ``a/x.py`` holds ``f``."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                tip_sha="c-main",
            )
            await repo.upsert_node("File", f"{PID}::file/ai-council/a/x.py", {
                "project_id": PID, "path": "ai-council/a/x.py", "name": "x.py",
            })
            await repo.upsert_node("Function", f"{PID}::python_function/a.x.f", {
                "project_id": PID, "name": "f", "file_path": "ai-council/a/x.py",
                "ast_fingerprint": "fp-f", "start_line": 1, "end_line": 9,
            })
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _entry(repo: Neo4jRepository, name: str, *, content_hash: str = "h1") -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": name, "type": "note", "content_hash": content_hash, "content": "body",
    })
    # `upsert_node` stamps updated_at with now; the entry here was written before the code checked.
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) "
        "SET k.updated_at = $written MERGE (k)-[:DOCUMENTS]->(f)",
        k=fqn, f=f"{PID}::python_function/a.x.f", written=WRITTEN,
    )
    return fqn


def _code_answer(**overrides: object) -> dict[str, object]:
    """A code task's verdict as the reviewer answers it (`knowledge_review.read_answer` accepts it)."""
    answer: dict[str, object] = {
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
        "still_holds": "yes", "divergence": "", "relation": "", "what": "",
        "grounds": [{"source": "diff", "ref": "", "quote": "drops"}], "checked_symbols": ["f"],
    }
    answer.update(overrides)
    return answer


def _pair_answer(relation: str, what: str = "new says 8 000, old says 2 000") -> dict[str, object]:
    return {
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": relation, "what": what,
        "grounds": [{"source": "other_entry", "ref": "", "quote": "2 000"}], "checked_symbols": [],
    }


def _stored(answer: dict[str, object], *, form: str, entry: str, other: str = "") -> str:
    """The verdict as the run stores it — `knowledge_review.verdict_json`'s shape."""
    return json.dumps({**answer, "form": form, "entry_fqn": entry, "other_entry_fqn": other}, sort_keys=True)


async def _record(
    repo: Neo4jRepository, fqn: str, *, run: str, at: datetime, answer_json: str,
    entry_hash: str = "h1", other_hash: str = "", held_because: tuple[str, ...] = (),
) -> None:
    lease = await lease_claim_reviews(
        repo, project_id=PID, run_id=run, limit=10, lease_for=timedelta(minutes=30),
        now=at + timedelta(minutes=1),
    )
    assert fqn in {item.request_fqn for item in lease.items}, "the request was leased"
    await record_claim_review_outcomes(repo, project_id=PID, run_id=run, now=at + timedelta(minutes=2), outcomes=[
        ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json=answer_json,
            model="sonnet", answered_by=("claude-sonnet-5",), reviewed_hash=entry_hash,
            other_reviewed_hash=other_hash, checked_sha=lease.checkout_sha,
            checked_committed_at=COMMITTED, passes=1, first_answered_by=("claude-sonnet-5",),
            prompt_identity="kr-1", held_because=held_because,
        ),
    ])
    await capture_code_checks(repo, project_id=PID, request_fqns=[fqn])


async def _code_task(
    repo: Neo4jRepository, entry: str, *, run: str = "run-1", at: datetime = T0,
    answer: dict[str, object] | None = None, entry_hash: str = "h1", held_because: tuple[str, ...] = (),
) -> str:
    """A code task down the producer's road: raised, leased, answered, recorded, its code captured."""
    spec = RequestSpec(
        entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash=entry_hash,
        code_signature=f"sig-{run}", reasons=(REASON_CODE_CHANGED,), not_before=at.isoformat(),
    )
    await _raise(repo, PID, [spec], at.isoformat())
    fqn = request_fqn(PID, spec)
    await _record(
        repo, fqn, run=run, at=at, entry_hash=entry_hash, held_because=held_because,
        answer_json=_stored(answer or _code_answer(), form=KNOWLEDGE_REVIEW_TASK_CODE, entry=entry),
    )
    return fqn


async def _pair_task(
    repo: Neo4jRepository, newer: str, other: str, relation: str, *, run: str = "run-p",
    at: datetime = T0,
) -> str:
    """A pair task down the producer's road: `raise_pair_reviews`, leased, answered, recorded."""
    await raise_pair_reviews(
        repo, project_id=PID, line={"fqn": MAIN, "incarnation": "1"},
        pairs=[PairSpec(entry_fqn=newer, entry_hash="h1", other_entry_fqn=other, other_entry_hash="h1",
                        written_at=WRITTEN)],
        now=at,
    )
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {entry_fqn: $e, other_entry_fqn: $o}) RETURN r.fqn AS fqn",
        e=newer, o=other,
    )
    [fqn] = [str(row["fqn"]) for row in rows]
    await _record(
        repo, fqn, run=run, at=at, other_hash="h1",
        answer_json=_stored(_pair_answer(relation), form=KNOWLEDGE_REVIEW_TASK_PAIR, entry=newer, other=other),
    )
    return fqn


async def _request(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=fqn)
    return dict(rows[0]["r"])


async def _read(repo: Neo4jRepository, *entries: str) -> dict[str, ReaderClaim]:
    return await claims_for_reader(repo, project_id=PID, repo_id=REPO, branch="main", entry_fqns=list(entries))


async def _positions(repo: Neo4jRepository) -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (c:KnowledgeClaim {project_id: $pid}) RETURN properties(c) AS c ORDER BY c.fqn", pid=PID,
    )
    return [{k: v for k, v in dict(r["c"]).items() if k not in ("updated_at", "created_at")} for r in rows]


async def _authored(repo: Neo4jRepository) -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid}) RETURN properties(k) AS k ORDER BY k.fqn", pid=PID,
    )
    return [dict(r["k"]) for r in rows]


class TestApplyAndUndo:
    async def test_apply_then_undo_leaves_the_line_as_it_was(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "e")
        before = await _positions(graph)
        fqn = await _code_task(graph, entry)

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn] == (APPLICATION_APPLIED, "")
        claim = (await _read(graph, entry))[entry].claim
        assert claim is not None and (claim.kind, claim.diverges_since, claim.outdated) == (
            "code_description", "", False,
        )
        assert claim.check.fingerprints == {"python_function/a.x.f": "fp-f"}, (
            "the verdict's code is what the line held on the commit checked"
        )
        request = await _request(graph, fqn)
        assert request["application"] == APPLICATION_APPLIED
        assert request["deltas"] == report.deltas

        undo = await undo_application(graph, project_id=PID, delta_fqn=report.deltas[0], actor="user-1")

        assert not undo.refused, undo.refused
        assert await _positions(graph) == before
        assert (await _read(graph, entry))[entry].standing == "unchecked"
        request = await _request(graph, fqn)
        assert (request["application"], request["applied_by"]) == (APPLICATION_UNDONE, "user-1")

        again = await apply_answered_reviews(graph, project_id=PID)
        assert fqn not in again.states, "an undone verdict was applied again on its own"

    async def test_an_author_s_edit_during_the_review_stops_the_verdict(self, graph: Neo4jRepository) -> None:
        """R-KR-23 on a real graph: the entry changes between the lease and the application."""
        entry = await _entry(graph, "e")
        fqn = await _code_task(graph, entry)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h2', k.content = 'edited'", k=entry,
        )

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_STALE
        assert await _positions(graph) == []

    async def test_an_edit_inside_the_delta_s_transaction_window_is_refused_there(
        self, graph: Neo4jRepository,
    ) -> None:
        """The plan reads the entry before the delta's transaction; an edit landing between the two
        is caught by the delta's own compare-and-set, not let through."""
        entry = await _entry(graph, "e")
        fqn = await _code_task(graph, entry)
        real = claim_application.apply_claim_delta

        async def edit_then_apply(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h3'", k=entry)
            return await real(*args, **kwargs)

        with patch.object(claim_application, "apply_claim_delta", edit_then_apply):
            report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_STALE
        assert await _positions(graph) == []


class TestMarks:
    """R-KR-48: a verdict marks; it never rewrites or hides the entry it judged."""

    async def test_a_description_the_newer_code_contradicts_is_marked_outdated_and_left_as_written(
        self, graph: Neo4jRepository,
    ) -> None:
        description, decision = await _entry(graph, "description"), await _entry(graph, "decision")
        before = await _authored(graph)
        no_longer = {"still_holds": "no", "divergence": "direct_contradiction", "what": "f keeps blank lines"}
        applied = [
            await _code_task(graph, description, run="run-d", answer=_code_answer(**no_longer)),
            await _code_task(graph, decision, run="run-k", answer=_code_answer(kind="decision", **no_longer)),
        ]

        report = await apply_answered_reviews(graph, project_id=PID)

        assert [report.states[fqn][0] for fqn in applied] == [APPLICATION_APPLIED, APPLICATION_APPLIED]
        assert await _authored(graph) == before, "no entry's text, title or hash was touched (R-KR-22)"
        read = await _read(graph, description, decision)
        outdated, diverges = read[description].claim, read[decision].claim
        assert outdated is not None and diverges is not None
        assert (outdated.outdated, outdated.diverges_since, outdated.divergence) == (
            True, "c-main", "f keeps blank lines",
        ), "the code checked is newer than the entry: the description is outdated since that commit"
        assert (diverges.outdated, diverges.diverges_since) == (False, "c-main"), (
            "a decision the code departs from stands; the code is marked as diverging (R-KR-14)"
        )

    async def test_a_pair_verdict_reaches_the_reader_as_replaced_by_and_touches_no_text(
        self, graph: Neo4jRepository,
    ) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        before = await _authored(graph)
        fqn = await _pair_task(graph, new, old, "replaces")

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_APPLIED
        assert await _authored(graph) == before
        read = await _read(graph, old, new)
        assert read[old].standing == "superseded"
        assert [r.claim.entry_fqn for r in read[new].replaces] == [old]
        replaced = read[old].claim
        assert replaced is not None and replaced.kind == "", (
            "the replaced entry had no position: it gets one that checks no code"
        )

    async def test_a_dispute_is_read_from_both_entries_with_the_reviewer_s_words(
        self, graph: Neo4jRepository,
    ) -> None:
        one, two = await _entry(graph, "one"), await _entry(graph, "two")
        await _pair_task(graph, two, one, "disputes")

        await apply_answered_reviews(graph, project_id=PID)

        read = await _read(graph, one, two)
        assert (read[one].standing, read[two].standing) == ("current", "current"), "a dispute hides nothing"
        assert [(r.claim.entry_fqn, r.wording) for r in read[two].disputes] == [
            (one, "new says 8 000, old says 2 000"),
        ]
        assert [r.claim.entry_fqn for r in read[one].disputes] == [two]

    async def test_a_code_and_a_pair_verdict_about_one_entry_both_apply_in_one_pass(
        self, graph: Neo4jRepository,
    ) -> None:
        """One delta per verdict: a delta holds one operation per entry, so two verdicts in one
        delta about the same entry would refuse each other."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        code = await _code_task(graph, new, run="run-c")
        pair = await _pair_task(graph, new, old, "replaces", run="run-p", at=T0 + timedelta(minutes=5))

        report = await apply_answered_reviews(graph, project_id=PID)

        assert (report.states[code][0], report.states[pair][0]) == (APPLICATION_APPLIED, APPLICATION_APPLIED)
        read = await _read(graph, old, new)
        assert read[old].standing == "superseded"
        checked = read[new].claim
        assert checked is not None and checked.kind == "code_description"

    async def test_what_a_code_verdict_read_reaches_its_position_and_outlives_a_pair_verdict(
        self, graph: Neo4jRepository,
    ) -> None:
        """KR-10 down the producer's road: the reviewer's names become the identities the capture
        resolved them to, its grounds land verbatim — and a later pair verdict, which reads no code,
        writes the position again with its relation without dropping either."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        answer = _code_answer(
            checked_symbols=["f", "not_in_the_graph"],
            grounds=[
                {"source": "diff", "ref": "", "quote": "drops"},
                {"source": "code", "ref": "a/x.py", "quote": "def f"},
            ],
        )
        await _code_task(graph, new, run="run-c", answer=answer)
        await apply_answered_reviews(graph, project_id=PID)
        await _pair_task(graph, new, old, "replaces", run="run-p", at=T0 + timedelta(minutes=5))
        await apply_answered_reviews(graph, project_id=PID)

        read = await _read(graph, old, new)
        assert read[old].standing == "superseded", "the pair verdict applied"
        claim = read[new].claim
        assert claim is not None
        assert claim.checked_symbols == ("python_function/a.x.f",)
        assert claim.grounds == (Ground("diff", "", "drops"), Ground("code", "a/x.py", "def f"))

    async def test_a_pair_whose_other_entry_was_edited_is_stale(self, graph: Neo4jRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        fqn = await _pair_task(graph, new, old, "replaces")
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h9'", k=old)

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_STALE
        assert await _positions(graph) == []


class TestWhatHoldsAVerdict:
    async def test_a_verdict_the_run_held_stays_held_and_no_pass_applies_it(self, graph: Neo4jRepository) -> None:
        """KR-32: a verdict its second opinion did not confirm is not a queue for a person — it is held,
        with its cause, and nothing applies it: not the applier's next pass, not a pass naming it."""
        entry = await _entry(graph, "e")
        reason = "the second opinion disagreed — claude-sonnet-5: outdated; claude-opus-5-5: nothing"
        fqn = await _code_task(graph, entry, held_because=(reason,), answer=_code_answer(
            still_holds="no", divergence="direct_contradiction", what="w",
        ))

        held = await apply_answered_reviews(graph, project_id=PID)
        again = await apply_answered_reviews(graph, project_id=PID)
        named = await apply_answered_reviews(graph, project_id=PID, request_fqns=[fqn])

        assert held.states[fqn][0] == APPLICATION_HELD
        assert again.states[fqn][0] == APPLICATION_HELD
        assert named.states[fqn][0] == APPLICATION_HELD
        stored = await _request(graph, fqn)
        assert (stored["application"], stored["held_because"]) == ("held", [reason]), "held says what holds it"
        assert await _positions(graph) == []
        assert held.deltas == again.deltas == named.deltas == []

    async def test_a_verdict_stored_as_a_proposal_reads_as_held(self, graph: Neo4jRepository) -> None:
        """An installation may hold rows written before KR-32 as ``proposed``: the applier reads them as
        held and rewrites the spelling; it does not apply them."""
        entry = await _entry(graph, "e")
        fqn = await _code_task(graph, entry, held_because=("the second opinion disagreed",))
        await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.application = 'proposed'", f=fqn)

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_HELD
        assert (await _request(graph, fqn))["application"] == "held"
        assert await _positions(graph) == []

    async def test_a_held_verdict_is_superseded_by_a_newer_one_applied(self, graph: Neo4jRepository) -> None:
        """Held is not forever: once a newer verdict on the same task and line applies, the held one is
        superseded — otherwise the count of held verdicts on System Health would only grow."""
        entry = await _entry(graph, "e")
        older = await _code_task(graph, entry, run="run-1", at=T0, held_because=("h",))
        await apply_answered_reviews(graph, project_id=PID)
        newer = await _code_task(graph, entry, run="run-2", at=T0 + timedelta(hours=1))

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[newer][0] == APPLICATION_APPLIED
        assert report.states[older][0] == APPLICATION_SUPERSEDED

    async def test_a_verdict_nobody_held_applies_on_its_own(self, graph: Neo4jRepository) -> None:
        """No precision floor, no agreement floor, no project-wide hold (KC-2.19): marks apply."""
        entry = await _entry(graph, "e")
        fqn = await _code_task(graph, entry, answer=_code_answer(
            still_holds="no", divergence="direct_contradiction", what="w",
        ))

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_APPLIED

    async def test_the_newest_verdict_on_an_entry_and_line_counts(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "e")
        older = await _code_task(graph, entry, run="run-1", at=T0)
        newer = await _code_task(graph, entry, run="run-2", at=T0 + timedelta(hours=1), answer=_code_answer(
            still_holds="no", divergence="direct_contradiction", what="`f` keeps blank lines now",
        ))

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[older][0] == APPLICATION_SUPERSEDED
        assert report.states[newer][0] == APPLICATION_APPLIED
        claim = (await _read(graph, entry))[entry].claim
        assert claim is not None and claim.divergence == "`f` keeps blank lines now"

    async def test_a_position_changed_after_it_was_read_is_not_overwritten(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "e")
        await _code_task(graph, entry, run="run-1", at=T0)
        await apply_answered_reviews(graph, project_id=PID)
        second = await _code_task(graph, entry, run="run-2", at=T0 + timedelta(hours=1))
        third = await _code_task(graph, entry, run="run-3", at=T0 + timedelta(hours=2),
                                 answer=_code_answer(still_holds="no", divergence="direct_contradiction",
                                                     what="the third word"))
        # Both were handed the first verdict's position; the third is applied first, by a pass naming it
        # (the road recording an answer takes).
        await apply_answered_reviews(graph, project_id=PID, request_fqns=[third])

        report = await apply_answered_reviews(graph, project_id=PID, request_fqns=[second])

        assert report.states[second][0] == APPLICATION_SUPERSEDED
        assert (await _read(graph, entry))[entry].claim.divergence == "the third word"  # type: ignore[union-attr]

    async def test_a_verdict_of_the_withdrawn_open_review_is_refused_with_its_cause(
        self, graph: Neo4jRepository,
    ) -> None:
        """Answers stored before KC-2.19 restated the entry; review restates nothing now."""
        entry = await _entry(graph, "e")
        spec = RequestSpec(
            entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="sig-old",
            reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(),
        )
        await _raise(graph, PID, [spec], T0.isoformat())
        fqn = request_fqn(PID, spec)
        await _record(graph, fqn, run="run-old", at=T0, answer_json=json.dumps({
            "entry_fqn": entry, "outcome": "reviewed", "reason": "",
            "position": {"text": "`f` drops blank lines", "kind": "code_description"},
            "code_check": {"verdict": "agrees", "divergence": "", "what": ""},
            "relations": [], "grounds": [{"source": "entry", "ref": "", "quote": "drops"}],
        }))

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn] == (APPLICATION_REFUSED, CAUSE_OPEN_FORM)
        assert await _positions(graph) == []


class TestTheAlarm:
    async def test_a_read_back_that_differs_from_the_write_raises_the_alarm(self, graph: Neo4jRepository) -> None:
        """R-KR-24: a write lands, something else rewrites the position before the read-back."""
        entry = await _entry(graph, "e")
        fqn = await _code_task(graph, entry)
        real_query = graph.query

        async def interfering(cypher: str, **params: Any) -> Any:  # noqa: ANN401
            if cypher == READ_BACK_CYPHER:
                await real_query("MATCH (c:KnowledgeClaim) SET c.state_hash = 'tampered'")
            return await real_query(cypher, **params)

        with patch.object(graph, "query", interfering):
            report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_MISMATCHED
        request = await _request(graph, fqn)
        assert request["application"] == APPLICATION_MISMATCHED
        assert request["mismatched"], "the alarm names the position that read back wrong"


class TestTheCodeAVerdictWasCheckedOn:
    async def test_a_line_that_left_the_commit_gives_its_symbols_an_unknown_fingerprint(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "e")
        spec = RequestSpec(
            entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="",
            reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(),
        )
        await _raise(graph, PID, [spec], T0.isoformat())
        fqn = request_fqn(PID, spec)
        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="run-1", limit=5, lease_for=timedelta(minutes=30),
            now=T0 + timedelta(minutes=1),
        )
        await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED,
            answer_json=_stored(_code_answer(), form=KNOWLEDGE_REVIEW_TASK_CODE, entry=entry),
            reviewed_hash="h1", checked_sha=lease.checkout_sha, checked_committed_at=COMMITTED, passes=1,
            first_answered_by=("claude-sonnet-5",), prompt_identity="kr-1",
        )], now=T0 + timedelta(minutes=2))
        await graph.query("MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c-moved'", b=MAIN)

        await capture_code_checks(graph, project_id=PID, request_fqns=[fqn])
        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[fqn][0] == APPLICATION_APPLIED
        claim = (await _read(graph, entry))[entry].claim
        assert claim is not None
        assert claim.check.fingerprints == {"python_function/a.x.f": UNKNOWN_FINGERPRINT}
        assert json.loads((await _request(graph, fqn))["checked_on_line"]) is False


class TestTheJournal:
    async def test_a_held_verdict_is_a_row_of_the_journal_without_a_delta(self, graph: Neo4jRepository) -> None:
        """KR-32: the journal is the screen's one feed, so a verdict nothing applied is in it — a row of
        its own, with what holds it, in time order among the deltas, counted in the total, on the line
        and the entry it is about; it has no position to undo."""
        held_entry, applied_entry = await _entry(graph, "held"), await _entry(graph, "applied")
        reason = "the second opinion disagreed — claude-opus-5-5: nothing"
        held = await _code_task(graph, held_entry, run="run-h", at=T0, held_because=(reason,))
        await _code_task(graph, applied_entry, run="run-a", at=T0 + timedelta(hours=1))
        await apply_answered_reviews(graph, project_id=PID, now=T0 + timedelta(hours=2))
        await apply_answered_reviews(graph, project_id=PID, now=T0 + timedelta(hours=3))

        everything = await list_claim_deltas(graph, project_id=PID)
        on_line = await list_claim_deltas(graph, project_id=PID, line_fqn=MAIN)
        of_entry = await list_claim_deltas(graph, project_id=PID, entry_fqn=held_entry)
        elsewhere = await list_claim_deltas(graph, project_id=PID, line_fqn=f"{PID}::branch/{REPO}/other")

        assert everything.total == 2 and len(everything.rows) == 2
        [row] = [r for r in everything.rows if r["op"] == JOURNAL_OP_HELD]
        assert row["request_fqn"] == held and row["fqn"] == held
        assert (row["entry_fqn"], row["entry_title"], row["line_fqn"], row["branch"]) == (
            held_entry, "held", MAIN, "main",
        )
        assert row["held_because"] == [reason]
        assert row["applied_at"] == (await _request(graph, held))["answered_at"], (
            "a held row stands where its verdict was answered, not where the last pass judged it"
        )
        assert (row["before"], row["after"], row["claim_fqn"], row["applied_by"], row["undone_at"]) == (
            "", "", "", "", "",
        ), "nothing was applied, so there is nothing to undo"
        assert json.loads(row["verdict"])["still_holds"] == "yes"
        assert on_line.total == 2
        assert [r["op"] for r in of_entry.rows] == [JOURNAL_OP_HELD] and of_entry.total == 1
        assert elsewhere.total == 0 and elsewhere.rows == []

    async def test_held_rows_and_deltas_page_as_one_feed(self, graph: Neo4jRepository) -> None:
        """Newest first across both kinds, and a page boundary never repeats or drops a row. A held
        row stands at the moment its verdict was answered: the applier judges a held verdict again on
        every pass, and a row that moved to the top each hour would bury the journal."""
        for n in range(4):
            entry = await _entry(graph, f"e{n}")
            at = T0 + timedelta(hours=n)
            await _code_task(graph, entry, run=f"run-{n}", at=at, held_because=("h",) if n % 2 else ())
            applied_at = (at + timedelta(minutes=30)).isoformat()
            with patch("graph_service.domain.claims._now", return_value=applied_at):
                await apply_answered_reviews(graph, project_id=PID, now=at + timedelta(minutes=30))

        first = await list_claim_deltas(graph, project_id=PID, limit=3)
        rest = await list_claim_deltas(graph, project_id=PID, offset=3, limit=3)

        assert (first.total, first.has_more(0), len(first.rows), len(rest.rows)) == (4, True, 3, 1)
        rows = [*first.rows, *rest.rows]
        assert [r["op"] for r in rows] == [JOURNAL_OP_HELD, "add", JOURNAL_OP_HELD, "add"]
        assert [r["applied_at"] for r in rows] == sorted((r["applied_at"] for r in rows), reverse=True)
        assert len({r["fqn"] for r in rows}) == 4

    async def test_a_proposal_stored_before_held_existed_is_a_held_row(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "e")
        fqn = await _code_task(graph, entry, held_because=("h",))
        await graph.query(
            "MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.application = 'proposed', r.application_at = $at",
            f=fqn, at=(T0 + timedelta(hours=1)).isoformat(),
        )

        page = await list_claim_deltas(graph, project_id=PID)

        assert [(r["op"], r["request_fqn"]) for r in page.rows] == [(JOURNAL_OP_HELD, fqn)]

    async def test_the_journal_pages_say_when_more_follow(self, graph: Neo4jRepository) -> None:
        for n in range(3):
            entry = await _entry(graph, f"e{n}")
            await _code_task(graph, entry, run=f"run-{n}", at=T0 + timedelta(hours=n))
        await apply_answered_reviews(graph, project_id=PID)

        first = await list_claim_deltas(graph, project_id=PID, line_fqn=MAIN, limit=2)
        rest = await list_claim_deltas(graph, project_id=PID, line_fqn=MAIN, offset=2, limit=2)

        assert (first.total, first.has_more(0), len(first.rows)) == (3, True, 2)
        assert (rest.has_more(2), len(rest.rows)) == (False, 1)
        assert {r["fqn"] for r in first.rows}.isdisjoint({r["fqn"] for r in rest.rows})
