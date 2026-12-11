"""The knowledge-review sweep against a real Neo4j (ADR-195, KC-2.3, KC-2.19): code that moved since a
position was checked raises one request, under the key of that state.

Review is raised by STATE, not by events: no test here sends an event, because the product sends
none — a change nobody announced is found by the sweep, which is the case "the event was lost".

WHAT TURNS THESE RED: each detection removed (code moved on the position's line, a branch reading a
position its code disagrees with — merged in, or anchored to code its overlay changed); a line's code
read through the overlay of a branch merged into it, so that what the line changed after the merge is
never seen; a request
created rather than merged on its key (the same state twice is two reviews); a newer state leaving the
older one pending; a review's own write raising a review; a save or an edit alone raising a check
against code, or ticket history reviewed at all (KC-D7); a standing request review no longer takes
left pending, or closed without its cause; an entry review set aside on its line — marked outdated,
or replaced there — raised again before its text changed (R-KR-49).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ConventionsForPathRequest
from ai_council_shared.agent_job_contract import TIER_CARRY, TIER_MEASURED
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.audit import NullAuditEmitter
from graph_service.domain import claim_carrying, claim_confirming
from graph_service.domain import repo_roots as repository_roots
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import (
    OVERLAY_RECIPE,
    record_merge,
    set_branch_parent,
    set_overlay_watermark,
    upsert_branch,
)
from graph_service.domain.claim_application import apply_answered_reviews, capture_code_checks
from graph_service.domain.claim_carry import (
    CARRY_CANDIDATE,
    CARRY_CARRIED,
    CARRY_HOLDOUT,
    CARRY_REFUSED,
    CAUSE_CARRIED,
    CarryAgreement,
    carry_agreements,
)
from graph_service.domain.claim_carrying import CarryFinding, carry_claim_reviews, list_carry_candidates
from graph_service.domain.claim_confirm import CAUSE_NO_FILE_CHANGED, CONFIRMED, UNCONFIRMED
from graph_service.domain.claim_confirming import (
    ConfirmReport,
    RaiseFinding,
    confirm_raises,
    list_unconfirmed_raises,
)
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_measuring import (
    CheckFinding,
    MeasureReport,
    complete_pending_checks,
    list_pending_checks,
)
from graph_service.domain.claim_pairs import (
    entries_to_pair,
)
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    knowledge_review_health,
    lease_claim_reviews,
    record_claim_review_outcomes,
    request_claim_reviews,
)
from graph_service.domain.claim_reviews import (
    CAUSE_BORROWED_NOT_A_CHANGE,
    CAUSE_CODE_AS_CHECKED,
    CAUSE_DISMISSED,
    CAUSE_KIND_NOT_CODE_CHECKED,
    CAUSE_LINE_INACTIVE,
    CAUSE_SAVE_IS_NOT_A_CHECK,
    CAUSE_TICKET_HISTORY,
    DEFAULT_CODE_QUIET_WINDOW,
    REASON_BORROWED,
    REASON_CODE_CAUGHT_UP,
    REASON_CODE_CHANGED,
    REASON_ENTRY_CHANGED,
    REASON_NEVER_CHECKED,
    REASON_OLD_BASE,
    Reading,
    RequestSpec,
    Serving,
    SweepReport,
    _raise,
    request_fqn,
    sweep_claim_reviews,
)
from graph_service.domain.claims import (
    REFUSED_CLAIM_CHANGED,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Ground,
    Provenance,
    ReaderClaim,
    Supersession,
    apply_claim_delta,
    code_check_on_line,
    fingerprints_on_line,
    label_for,
    stored_claim,
)
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import plan_operators, statement_name

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "88888888-8888-8888-8888-888888888888"
REPO = "99999999-9999-9999-9999-999999999999"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat"))
F = "python_function/m.f"
QUIET = timedelta(minutes=10)
CODE_QUIET = DEFAULT_CODE_QUIET_WINDOW

pytestmark = [
    pytest.mark.integration, pytest.mark.asyncio,
    pytest.mark.requirement("R-KR-01", "R-KR-02", "R-KR-04", "R-KR-05", "R-KR-06", "R-KR-49"),
]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Lines ``main`` ← ``feat``; ``m.py`` holds ``f`` in the base."""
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
            )
            # A line somebody works on: it has a commit on record (KR-16), and it moved off the tip it was
            # born at — cut from main at ``cut`` and committed to since, now at ``s1``. A line still at its
            # first recorded tip is a snapshot nobody works on (KR-19).
            for tip in ("cut", "s1"):
                await upsert_branch(repo, project_id=PID, repo_id=REPO, name="feat", tip_sha=tip)
            await set_branch_parent(repo, project_id=PID, repo_id=REPO, child="feat", parent="main")
            await repo.upsert_node("File", f"{PID}::file/ai-council/m.py", {
                "project_id": PID, "path": "ai-council/m.py", "name": "m.py",
            })
            await _function(repo, PID, "fp-base")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _function(repo: Neo4jRepository, layer: str, fingerprint: str) -> None:
    await repo.upsert_node("Function", f"{layer}::{F}", {
        "project_id": layer, "name": "f", "file_path": "ai-council/m.py",
        "ast_fingerprint": fingerprint,
    })


async def _entry(
    repo: Neo4jRepository, name: str, *, content_hash: str = "h1", **props: Any,  # noqa: ANN401
) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node(
        "KnowledgeEntry", fqn, {"project_id": PID, "title": name, "content_hash": content_hash, **props},
    )
    return fqn


async def _edit(repo: Neo4jRepository, entry: str, content_hash: str) -> None:
    """An author's edit as the store keeps it: a new body hash and the time it was written."""
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content_hash = $h, k.updated_at = datetime()",
        f=entry, h=content_hash,
    )


async def _position(
    repo: Neo4jRepository,
    branch: str,
    entry: str,
    *,
    content_hash: str = "h1",
    outdated: bool = False,
    kind: str = "code_description",
) -> str:
    """A reviewed position, checked against the line's code the way the applier checks it — marked
    outdated since ``c1`` when ``outdated``, on code newer than the entry."""
    check = await code_check_on_line(
        repo, project_id=PID, repo_id=REPO, branch=branch, commit="c1", text="`f` adds one",
    )
    content = ClaimContent(
        kind="code_description", check=check, diverges_since="c1", divergence="f adds two",
        code_committed_at="2026-10-01T10:00:00+00:00", written_at="2026-09-29T00:00:00+00:00",
    ) if outdated else ClaimContent(
        kind=kind,  # type: ignore[arg-type]
        check=check,
        # A measurement carries its date or the applier refuses it (R-KR-15).
        measured_at="2026-09-29T00:00:00+00:00" if kind == "measurement" else "",
    )
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, branch), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read=content_hash, content=content,
    )])
    assert not outcome.refused, outcome.refused
    return outcome.applied[0].claim_fqn


async def _sweep(
    repo: Neo4jRepository,
    *,
    now: datetime | None = None,
    paused: bool = False,
    code_quiet_window: timedelta = CODE_QUIET,
    active_days: int = 0,
) -> SweepReport:
    """One pass on the SHIPPED windows: ten minutes after an edit, six hours after a commit (KR-6).
    A test about the edit alone passes ``code_quiet_window=timedelta(0)`` and says why. No line is judged
    by its age unless ``active_days`` names the activity window (KR-16) — the tests of lines nobody works
    on pass the shipped one; a line still at its first recorded tip is not served either way (KR-19)."""
    return await sweep_claim_reviews(
        repo, project_id=PID, quiet_window=QUIET, code_quiet_window=code_quiet_window,
        now=now, serving=Serving(paused=paused, active_days=active_days),
    )


async def _requests(repo: Neo4jRepository, status: str = "pending") -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE r.status = $status "
        "RETURN properties(r) AS r ORDER BY r.raised_at, r.fqn",
        pid=PID, status=status,
    )
    return [dict(row["r"]) for row in rows]


async def _ever_raised(repo: Neo4jRepository) -> list[str]:
    """Every request of the project, whatever became of it."""
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) RETURN r.fqn AS fqn ORDER BY fqn", pid=PID,
    )
    return [str(row["fqn"]) for row in rows]


def _short(request: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    return (
        str(request["entry_fqn"]).rsplit("/", 1)[-1],
        str(request["line_fqn"]).rsplit("/", 1)[-1],
        tuple(request["reasons"]),
    )


async def _diverging(
    repo: Neo4jRepository,
    entry: str,
    *,
    code_committed_at: str,
    written_at: str,
    kind: str = "code_description",
) -> None:
    """A position whose divergence was found on commit ``c1`` of main, made at ``code_committed_at``,
    for the entry version written at ``written_at`` — as the applier writes one (KC-2.7).

    A DESCRIPTION by default: since R-KR-58 a decision gets no code task of any reason, so a
    decision here would measure the exemption rather than the catch-up it is written for.
    """
    check = await code_check_on_line(
        repo, project_id=PID, repo_id=REPO, branch="main", commit="c1", text="`f` adds one",
    )
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1",
        content=ClaimContent(
            kind=kind, check=check, diverges_since="c1",  # type: ignore[arg-type]
            divergence="f adds two", code_committed_at=code_committed_at, written_at=written_at,
        ),
    )])
    assert not outcome.refused, outcome.refused


async def _edited_at(repo: Neo4jRepository, entry: str, moment: datetime) -> None:
    """Pin the entry's last edit, so a test about the CODE window is not also measuring the clock:
    an entry is stored with ``updated_at`` of now, and now is later than any commit a test invents."""
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.updated_at = datetime($at)",
        f=entry, at=moment.isoformat(),
    )


async def _main_at(repo: Neo4jRepository, sha: str, committed_at: str) -> None:
    await repo.query(
        "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = $sha, b.tip_committed_at = $at",
        b=f"{PID}::branch/{REPO}/main", sha=sha, at=committed_at,
    )


class TestALineThatCaughtUpWithItsEntry:
    """A divergence found on code older than the entry says nothing about the work the entry
    describes — measured 2026-10-01, every description divergence on ai_council was an entry about
    uncommitted work checked at an older tip. When the line moves to code as new as the entry, the
    verdict is asked again there, even if the fingerprinted code did not move (KC-2.7)."""

    WRITTEN = "2026-10-01T09:00:00+00:00"

    async def test_a_line_newer_than_the_entry_raises_the_review_again(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _main_at(graph, "c1", "2026-09-29T17:00:00+00:00")
        await _diverging(graph, entry, code_committed_at="2026-09-29T17:00:00+00:00", written_at=self.WRITTEN)
        assert (await _sweep(graph)).found == {}, "the line still stands on the commit checked"

        await _main_at(graph, "c2", "2026-10-01T12:00:00+00:00")
        report = await _sweep(graph)

        assert report.found == {REASON_CODE_CAUGHT_UP: 1}
        assert [_short(r) for r in await _requests(graph)] == [("a", "main", (REASON_CODE_CAUGHT_UP,))]
        assert (await _sweep(graph)).raised == 0, "the same commit raised it twice"

    async def test_a_move_to_code_still_older_than_the_entry_raises_nothing(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _diverging(graph, entry, code_committed_at="2026-09-29T17:00:00+00:00", written_at=self.WRITTEN)
        await _main_at(graph, "c2", "2026-09-30T08:00:00+00:00")

        assert (await _sweep(graph)).found == {}

    async def test_a_divergence_found_on_code_as_new_as_the_entry_is_not_asked_again(
        self, graph: Neo4jRepository,
    ) -> None:
        """That divergence was judged on the code the entry is about: only a code change asks again."""
        entry = await _entry(graph, "a")
        await _diverging(graph, entry, code_committed_at="2026-10-01T10:00:00+00:00", written_at=self.WRITTEN)
        await _main_at(graph, "c2", "2026-10-01T12:00:00+00:00")

        assert (await _sweep(graph)).found == {}

    async def test_an_unknown_order_raises_nothing(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _diverging(graph, entry, code_committed_at="", written_at=self.WRITTEN)
        await _main_at(graph, "c2", "2026-10-01T12:00:00+00:00")

        assert (await _sweep(graph)).found == {}

    @pytest.mark.requirement("R-KR-58")
    async def test_a_decision_that_the_line_caught_up_with_is_not_asked_again(
        self, graph: Neo4jRepository,
    ) -> None:
        """The catch-up is a code task like any other, and a decision takes none (KR-7)."""
        entry = await _entry(graph, "a")
        await _main_at(graph, "c1", "2026-09-29T17:00:00+00:00")
        await _diverging(
            graph, entry, code_committed_at="2026-09-29T17:00:00+00:00", written_at=self.WRITTEN,
            kind="decision",
        )
        await _main_at(graph, "c2", "2026-10-01T12:00:00+00:00")

        report = await _sweep(graph)

        assert report.found == {}
        assert await _requests(graph) == []
        assert report.kind_exempt == 1


class TestOwnPositions:
    async def test_an_edit_alone_raises_no_review(self, graph: Neo4jRepository) -> None:
        """KC-2.19 (R-KR-01): an edit is not a reason to check an entry against code — the line may
        not hold the work the new text describes. What an edit asks about is the entries it now
        resembles (a pair task, KC-2.20)."""
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _edit(graph, entry, "h2")

        report = await _sweep(graph)

        assert (report.found, await _ever_raised(graph)) == ({}, [])

    async def test_code_moved_on_the_line_with_no_event_sent_raises_a_review(
        self, graph: Neo4jRepository,
    ) -> None:
        """Nothing announces this change — no event exists for it. The sweep finds it anyway: the
        case "the event was lost" is the ordinary case here."""
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")

        await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [("a", "main", (REASON_CODE_CHANGED,))]

    async def test_a_review_s_own_write_raises_no_review(self, graph: Neo4jRepository) -> None:
        """The review writes a position: no entry text moves, no code moves — nothing to raise."""
        entry = await _entry(graph, "a")
        await _sweep(graph)
        await _position(graph, "main", entry)

        report = await _sweep(graph)

        assert (report.found, await _requests(graph)) == ({}, [])

    async def test_the_same_state_found_twice_is_one_request(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")

        first = await _sweep(graph)
        second = await _sweep(graph)

        assert (first.raised, first.already) == (1, 0)
        assert (second.raised, second.already) == (0, 1), "the same state raised a second review"
        assert len(await _requests(graph)) == 1

    async def test_a_newer_state_obsoletes_the_request_of_the_older_one(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")
        await _sweep(graph)
        await _function(graph, PID, "fp-newer")

        report = await _sweep(graph)

        assert report.obsoleted == 1
        [pending], [obsolete] = await _requests(graph), await _requests(graph, "obsolete")
        assert pending["code_signature"] != obsolete["code_signature"]

    async def test_an_edit_after_the_code_moved_asks_about_the_text_now_after_the_quiet_window(
        self, graph: Neo4jRepository,
    ) -> None:
        """The edit is no reason of its own, but the task is about the text as it is: the request of
        the old text is obsolete, and the new one waits until the author stops typing.

        The code window is switched off here so the edit window is what is being measured; the two
        together are `TestACodeTaskWaitsForTheCodeWindow`.
        """
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")
        await _sweep(graph, code_quiet_window=timedelta(0))
        await _edit(graph, entry, "h2")

        report = await _sweep(graph, code_quiet_window=timedelta(0))

        assert report.obsoleted == 1
        request = (await _requests(graph))[0]
        assert (request["entry_hash"], tuple(request["reasons"])) == ("h2", (REASON_CODE_CHANGED,))
        edited = await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $f}) RETURN toString(k.updated_at) AS at", f=entry,
        )
        expected = datetime.fromisoformat(str(edited[0]["at"])) + QUIET
        assert datetime.fromisoformat(str(request["not_before"])) == expected.astimezone(UTC)

    @pytest.mark.requirement("R-KR-34")
    async def test_a_code_move_is_timed_from_the_sweep_that_saw_it(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")
        swept = datetime.now(UTC) + timedelta(minutes=40)

        await _sweep(graph, now=swept)

        request = (await _requests(graph))[0]
        assert request["event_at"] == request["raised_at"] == swept.isoformat()

    async def test_a_deleted_line_is_not_swept(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _position(graph, "feat", entry)
        await _function(graph, PID, "fp-new")
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat", status="deleted")

        await _sweep(graph)

        assert await _requests(graph) == []


@pytest.mark.requirement("R-KR-01")
class TestACodeTaskWaitsForTheCodeWindow:
    """KR-6: a task raised by a move of code is not taken until the code has been quiet for six
    hours, so a day's series of commits is one review of the last of them.

    Measured on stable over five days to 2026-10-20: of 607 answers 204 were repeats of an entry
    already answered (33,6 %), and 300 of 1 118 requests went obsolete before anybody answered
    (26,8 %) — the code moved again while the request waited.

    WHAT TURNS THIS RED: the code window not applied (`_not_before` ignoring ``code_at``); the min
    taken instead of the max; the deadline timed from the first commit of a series rather than the
    last; a person's request leaving the wait where it was.
    """

    LEASE = timedelta(minutes=30)
    COMMITTED = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)
    #: Long before the commit, so the edit window is never what decides here.
    EDITED = datetime(2026, 10, 20, 8, 0, tzinfo=UTC)

    async def _moved(self, graph: Neo4jRepository, name: str = "a") -> str:
        """An entry with a checked position, its text last edited at `EDITED`, and its code moved
        on main by a commit made at `COMMITTED`."""
        entry = await _entry(graph, name)
        await _position(graph, "main", entry)
        await _edited_at(graph, entry, self.EDITED)
        await _function(graph, PID, "fp-new")
        await _main_at(graph, "s2", self.COMMITTED.isoformat())
        return entry

    async def _taken(self, graph: Neo4jRepository, at: datetime) -> list[str]:
        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id=f"run-{at.isoformat()}", limit=5,
            lease_for=self.LEASE, now=at,
        )
        return [item.entry_fqn for item in lease.items]

    async def test_the_request_is_due_a_window_after_the_commit_and_not_before(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await self._moved(graph)

        await _sweep(graph, now=self.COMMITTED + timedelta(minutes=5))

        [request] = await _requests(graph)
        assert datetime.fromisoformat(str(request["not_before"])) == self.COMMITTED + CODE_QUIET
        assert request["event_at"] == self.COMMITTED.isoformat(), (
            "the request says the change happened at the commit, not when the sweep noticed it"
        )
        assert await self._taken(graph, self.COMMITTED + CODE_QUIET - timedelta(minutes=1)) == []
        assert await self._taken(graph, self.COMMITTED + CODE_QUIET) == [entry]

    async def test_a_second_commit_inside_the_window_starts_the_wait_again(
        self, graph: Neo4jRepository,
    ) -> None:
        """The sliding window needs no code of its own: a new commit is a new signature, so the
        standing request is set aside and the new one is timed from the second commit."""
        await self._moved(graph)
        await _sweep(graph, now=self.COMMITTED + timedelta(minutes=5))

        second = self.COMMITTED + timedelta(hours=2)
        await _function(graph, PID, "fp-newer")
        await _main_at(graph, "s3", second.isoformat())
        report = await _sweep(graph, now=second + timedelta(minutes=5))

        assert report.obsoleted == 1, "the request about the older code is set aside"
        [request] = await _requests(graph)
        assert datetime.fromisoformat(str(request["not_before"])) == second + CODE_QUIET
        assert await self._taken(graph, self.COMMITTED + CODE_QUIET) == [], (
            "the series is one review, timed from its last commit"
        )

    async def test_with_the_window_switched_off_only_the_edit_window_is_left(
        self, graph: Neo4jRepository,
    ) -> None:
        """The control on the three above: the SAME world, the same commit, and the only thing
        changed is the number. 0 is the behaviour before KR-6, so there is no flag beside it, and a
        detection with no code event behind it keeps exactly this answer."""
        await self._moved(graph)

        await _sweep(
            graph, now=self.COMMITTED + timedelta(minutes=5), code_quiet_window=timedelta(0),
        )

        [request] = await _requests(graph)
        assert datetime.fromisoformat(str(request["not_before"])) == self.EDITED + QUIET, (
            "with the code window switched off a code task waits only for the entry's own edit"
        )

    async def test_a_person_asking_for_it_lifts_the_wait(self, graph: Neo4jRepository) -> None:
        """Invariant 6 of the tracker (R-KR-53): a person's request is outside the budget AND
        outside the wait. They asked now."""
        entry = await self._moved(graph)
        await _sweep(graph, now=self.COMMITTED + timedelta(minutes=5))
        asked_at = self.COMMITTED + timedelta(minutes=30)

        answer = await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[entry], requested_by="u1", now=asked_at,
        )

        assert (answer.requested, answer.not_waiting) == ([entry], [])
        [request] = await _requests(graph)
        assert datetime.fromisoformat(str(request["not_before"])) == asked_at
        assert await self._taken(graph, asked_at) == [entry]


@pytest.mark.requirement("R-KR-01", "R-KR-54")
class TestASaveAloneIsNotACodeCheck:
    """KC-D7: an entry is written from a working tree, often before the line holds the work it
    describes. Checking it against the line's code because it was saved asked "is the code there
    yet?" and answered "no" for 103 of 151 verdicts on ai_council (2026-10-06)."""

    async def test_an_entry_saved_since_review_began_raises_nothing_by_its_save(
        self, graph: Neo4jRepository,
    ) -> None:
        await _sweep(graph, now=datetime.now(UTC))
        new = await _entry(graph, "new")
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $f}) SET k.updated_at = datetime()", f=new)
        await anchor_entry(graph, project_id=PID, entry_fqn=new,
                           anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c1")])

        report = await _sweep(graph)

        assert (report.found, await _ever_raised(graph)) == ({}, [])


@pytest.mark.requirement("R-KR-46")
class TestTicketHistoryIsNotReviewed:
    """An entry distilled from a ticket is the history of how the system developed — checking it
    against today's code is a category error, and on keycloak it was almost all of the spend."""

    async def test_code_moved_under_a_distilled_entry_raises_no_review(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "t", provenance_source=SOURCE_DISTILL)
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph)

        # Not raised at all — a request raised and closed in the same pass still says the sweep
        # took ticket history for something to review.
        assert (report.raised, await _ever_raised(graph)) == (0, [])

    async def test_the_same_move_under_a_person_s_entry_raises_one(self, graph: Neo4jRepository) -> None:
        """Control: the same position and the same move of code, under an entry a session wrote."""
        entry = await _entry(graph, "p", provenance_source="session")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")

        await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [("p", "main", (REASON_CODE_CHANGED,))]


async def _standing(repo: Neo4jRepository, entry: str, *reasons: str, branch: str = "main") -> str:
    """A pending request as an earlier sweep left it — the shape `RAISE_CYPHER` writes."""
    fqn = f"{PID}::claim-review/standing-{branch}-{entry.rsplit('/', 1)[-1]}"
    await repo.query(
        "CREATE (r:ClaimReviewRequest:Entity {fqn: $fqn, project_id: $pid, entry_fqn: $entry, "
        "line_fqn: $line, incarnation: '1', entry_hash: 'h1', code_signature: '', reasons: $reasons, "
        "status: 'pending', raised_at: '2026-10-06T10:00:00+00:00', not_before: '', "
        "event_at: '2026-10-06T10:00:00+00:00'})",
        fqn=fqn, pid=PID, entry=entry, line=f"{PID}::branch/{REPO}/{branch}", reasons=list(reasons),
    )
    return fqn


@pytest.mark.requirement("R-KR-01", "R-KR-46")
class TestStandingRequestsOutOfScopeAreClosed:
    """What earlier sweeps raised and the review no longer takes is closed with its cause — not left
    for a run to spend a review on, and not `failed`, which would read as the reviewer's fault."""

    async def test_a_standing_request_for_ticket_history_is_closed_with_its_cause(
        self, graph: Neo4jRepository,
    ) -> None:
        await _standing(graph, await _entry(graph, "t", provenance_source=SOURCE_DISTILL), REASON_CODE_CHANGED)
        await _standing(graph, await _entry(graph, "p"), REASON_CODE_CHANGED)

        report = await _sweep(graph)

        closed = await _requests(graph, "obsolete")
        assert [(_short(r)[0], r["cause"]) for r in closed] == [("t", CAUSE_TICKET_HISTORY)]
        assert [_short(r)[0] for r in await _requests(graph)] == ["p"], "control: a person's entry waits"
        assert report.closed == 1

    async def test_a_standing_request_raised_only_by_a_save_or_an_edit_is_closed(
        self, graph: Neo4jRepository,
    ) -> None:
        await _standing(graph, await _entry(graph, "saved"), REASON_NEVER_CHECKED)
        await _standing(graph, await _entry(graph, "edited"), REASON_ENTRY_CHANGED)
        await _standing(graph, await _entry(graph, "also-moved"), REASON_ENTRY_CHANGED, REASON_CODE_CHANGED)

        report = await _sweep(graph)

        closed = await _requests(graph, "obsolete")
        assert sorted((_short(r)[0], r["cause"]) for r in closed) == [
            ("edited", CAUSE_SAVE_IS_NOT_A_CHECK), ("saved", CAUSE_SAVE_IS_NOT_A_CHECK),
        ]
        assert [_short(r)[0] for r in await _requests(graph)] == ["also-moved"], (
            "a request with a reason review still takes stays — only the retired reason is out of scope"
        )
        assert report.closed == 2

    async def test_a_draft_still_raises_nothing(self, graph: Neo4jRepository) -> None:
        """Delivery's own filter still holds: a draft is nobody's to review until it is published."""
        draft = await _entry(graph, "draft")
        await _position(graph, "main", draft)
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $f}) SET k.is_draft = 'true'", f=draft)
        await _function(graph, PID, "fp-new")

        await _sweep(graph)

        assert await _requests(graph) == []


@pytest.mark.requirement("R-KR-58")
class TestADecisionGetsNoCodeTask:
    """Invariant 3 of the programme: a decision and a measurement are not checked against code, so
    no detection raises a code task for a position of either kind, and a standing one is closed
    (KR-7). Measured on stable 2026-10-20: 228 of 614 standing code tasks stood on such a position,
    and 556 of 1 034 answered over five days.
    """

    async def test_a_move_under_a_decision_raises_nothing_and_is_counted(
        self, graph: Neo4jRepository,
    ) -> None:
        await _position(graph, "main", await _entry(graph, "dec"), kind="decision")
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph)

        assert await _requests(graph) == []
        assert report.kind_exempt == 1, "the position passed over is counted"

    async def test_a_move_under_a_measurement_raises_nothing(self, graph: Neo4jRepository) -> None:
        await _position(graph, "main", await _entry(graph, "meas"), kind="measurement")
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph)

        assert await _requests(graph) == []
        assert report.kind_exempt == 1

    async def test_the_same_move_under_a_description_raises_one(self, graph: Neo4jRepository) -> None:
        """Control: the rule reads the KIND, not every position."""
        await _position(graph, "main", await _entry(graph, "desc"))
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [
            ("desc", "main", (REASON_CODE_CHANGED,)),
        ]
        assert report.kind_exempt == 0

    async def test_each_position_is_judged_by_its_own_kind(self, graph: Neo4jRepository) -> None:
        """An entry holds one position per line: a decision on one line and a description on another
        are two rulings, not one."""
        entry = await _entry(graph, "both")
        await _position(graph, "main", entry, kind="decision")
        await _position(graph, "feat", entry)
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [
            ("both", "feat", (REASON_CODE_CHANGED,)),
        ]
        assert report.kind_exempt == 1

    async def test_a_standing_code_request_on_a_decision_is_closed_with_its_cause(
        self, graph: Neo4jRepository,
    ) -> None:
        dec = await _entry(graph, "dec")
        await _position(graph, "main", dec, kind="decision")
        await _standing(graph, dec, REASON_CODE_CHANGED)
        desc = await _entry(graph, "desc")
        await _position(graph, "main", desc)
        await _standing(graph, desc, REASON_CODE_CHANGED)
        # The tasks stand because `f` moved under both — over the code checked a task is no question
        # at all, and is closed for that (KR-14), whatever the kind.
        await _function(graph, PID, "fp-f-moved")

        report = await _sweep(graph)

        closed = [r for r in await _requests(graph, "obsolete") if r.get("cause")]
        assert [(_short(r)[0], r["cause"]) for r in closed] == [("dec", CAUSE_KIND_NOT_CODE_CHECKED)]
        assert [_short(r)[0] for r in await _requests(graph)] == ["desc"], "control: a description waits"
        assert report.closed == 1

    async def test_a_borrowed_request_about_a_decision_is_closed_too(
        self, graph: Neo4jRepository,
    ) -> None:
        """A branch's request is about the position its line READS, which stands on another line —
        so the entry holds none on the request's own line. Found by the live smoke on 2026-10-20:
        the sweep stopped raising these and nothing closed the ones already standing."""
        dec = await _entry(graph, "dec")
        await _position(graph, "main", dec, kind="decision")
        await _standing(graph, dec, REASON_BORROWED, branch="feat")
        desc = await _entry(graph, "desc")
        await _position(graph, "main", desc)
        await _standing(graph, desc, REASON_BORROWED, branch="feat")

        await _sweep(graph)

        closed = await _requests(graph, "obsolete")
        assert [(_short(r)[0], r["cause"]) for r in closed] == [("dec", CAUSE_KIND_NOT_CODE_CHECKED)]
        assert [_short(r)[0] for r in await _requests(graph)] == ["desc"], (
            "control: the entry whose position the code does check keeps its request"
        )

    async def test_a_person_asking_for_one_is_told_why_it_has_no_answer(
        self, graph: Neo4jRepository,
    ) -> None:
        """R-KR-53 puts a person's wish outside the budget and the wait — it cannot make a question
        answerable that has no answer."""
        dec = await _entry(graph, "dec")
        await _position(graph, "main", dec, kind="decision")
        await _standing(graph, dec, REASON_CODE_CHANGED)

        answer = await request_claim_reviews(
            graph, project_id=PID, entry_fqns=[dec], requested_by="u1",
        )

        assert (answer.requested, answer.not_waiting) == ([], [])
        assert answer.not_checked_by_code == [dec]

    async def test_an_edit_of_the_text_asks_the_old_base_whole_again(
        self, graph: Neo4jRepository,
    ) -> None:
        """Rule 3 of KR-7: the first check of a text is the one that says the kind, and an edit is a
        new text. An entry no review has given a verdict on is asked whole, and asked again once its
        text changes — the path by which a kind, once wrong, stops being wrong.
        """
        entry = await _entry(graph, "fresh")
        # The old base is a LINE's own entries: anchored there, and their line's code newer than
        # their last edit. Without the anchor the sweep sees no entry of main at all.
        await _written_on(graph, entry, "main", "c2")
        await _main_at(graph, "c2", "2026-10-10T00:00:00+00:00")
        await _edited_at(graph, entry, datetime(2026, 10, 1, tzinfo=UTC))

        first = await sweep_claim_reviews(
            graph, project_id=PID, quiet_window=QUIET, code_quiet_window=CODE_QUIET, reading=Reading({}),
        )
        assert [_short(r)[2] for r in await _requests(graph)] == [(REASON_OLD_BASE,)], first.found

        await _edit(graph, entry, "h2")
        await _edited_at(graph, entry, datetime(2026, 10, 2, tzinfo=UTC))
        await sweep_claim_reviews(
            graph, project_id=PID, quiet_window=QUIET, code_quiet_window=CODE_QUIET, reading=Reading({}),
        )

        assert [(_short(r)[2], r["entry_hash"]) for r in await _requests(graph)] == [
            ((REASON_OLD_BASE,), "h2"),
        ], "the new text is asked whole in its own right"
        assert [r["entry_hash"] for r in await _requests(graph, "obsolete")] == ["h1"], (
            "and the question about the old text is set aside, not asked twice"
        )


async def _written_on(repo: Neo4jRepository, entry: str, branch: str, sha: str) -> None:
    """``entry`` anchored on ``branch`` at ``sha`` and documenting ``f``: the sweep's detection 0 writes
    its position — the code it was written on, no verdict (KC-2.20)."""
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $e}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
        e=entry, f=f"{PID}::{F}",
    )
    await repo.query("MATCH (b:Branch {fqn: $b}) SET b.tip_sha = $sha", b=f"{PID}::branch/{REPO}/{branch}", sha=sha)
    await anchor_entry(repo, project_id=PID, entry_fqn=entry,
                       anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=sha)])


async def _feat_overlay(repo: Neo4jRepository, fingerprint: str) -> None:
    await repo.upsert_node("File", f"{FEAT_OVERLAY}::file/ai-council/m.py", {
        "project_id": FEAT_OVERLAY, "path": "ai-council/m.py", "name": "m.py",
    })
    await _function(repo, FEAT_OVERLAY, fingerprint)
    await set_overlay_watermark(repo, project_id=PID, repo_id=REPO, name="feat", sha="s1")


class TestABranchMergedIntoTheLineDoesNotStandInForItsCode:
    """A branch merged into ``main`` keeps its overlay — its copy of the files it changed, as of its tip
    (merged branches are still reviewed, ADR-171). ``main`` holds those commits in its own code, and
    moves on after the merge. Read through the merged branch's overlay, ``main``'s code is that old
    copy for good, and a change ``main`` makes there afterwards is never seen (the live smoke leg,
    2026-10-08: ``total_on_hand`` moved on main, no code task was raised)."""

    async def _merged_with_its_copy(self, graph: Neo4jRepository) -> None:
        await _feat_overlay(graph, "fp-base")
        await record_merge(graph, project_id=PID, repo_id=REPO, source="feat", target="main")

    async def test_the_line_reads_its_own_code_and_not_the_merged_copy(self, graph: Neo4jRepository) -> None:
        await self._merged_with_its_copy(graph)
        await _function(graph, PID, "fp-after-the-merge")

        on_main = await fingerprints_on_line(graph, project_id=PID, repo_id=REPO, branch="main", identities=[F])
        on_feat = await fingerprints_on_line(graph, project_id=PID, repo_id=REPO, branch="feat", identities=[F])

        assert on_main == {F: "fp-after-the-merge"}
        assert on_feat == {F: "fp-base"}, "the merged branch itself still reads its own overlay"

    async def test_code_main_moved_after_the_merge_raises_a_code_task(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await self._merged_with_its_copy(graph)
        await _written_on(graph, entry, "main", "s0")
        await _sweep(graph)
        await _function(graph, PID, "fp-after-the-merge")

        await _sweep(graph, now=datetime.now(UTC) + 2 * QUIET)

        assert [_short(r) for r in await _requests(graph)] == [("a", "main", (REASON_CODE_CHANGED,))]


@pytest.mark.requirement("R-KR-30")
class TestAPositionNoReviewCheckedIsNotReviewedOnEveryLaggingBranch:
    """A position detection 0 wrote records the code an entry was written on; no review checked it.
    A branch whose code differs from it reads it with a label (R-KR-30) — a review per branch would be
    «saved and never checked» once for every branch. Measured 2026-10-07: the first sweep with
    detection 0 raised 10 710 such requests on 25 release and fix branches that lag their base."""

    async def test_a_branch_reading_main_s_unchecked_position_on_other_code_raises_nothing(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _written_on(graph, entry, "main", "c1")
        await _sweep(graph)
        await _feat_overlay(graph, "fp-feat")

        report = await _sweep(graph)

        assert (report.found, await _requests(graph)) == ({}, [])

    async def test_a_position_merged_in_unchecked_is_still_measured_against_the_line_it_joined(
        self, graph: Neo4jRepository,
    ) -> None:
        """The entry was written on feat's code and feat is part of main now: main's code differing
        from it is main's own change since — the entry's code moved (R-KR-02), not a lag."""
        await _feat_overlay(graph, "fp-feat")
        entry = await _entry(graph, "a")
        await _written_on(graph, entry, "feat", "s1")
        await _sweep(graph)
        await record_merge(graph, project_id=PID, repo_id=REPO, source="feat", target="main")
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat", status="merged")
        await graph.query("MATCH (n:Entity {project_id: $o}) DETACH DELETE n", o=FEAT_OVERLAY)
        await _function(graph, PID, "fp-resolved")

        await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [("a", "main", (REASON_BORROWED,))]

    @pytest.mark.parametrize("checked", [False, True], ids=["unchecked-is-closed", "checked-waits"])
    async def test_a_standing_request_about_an_unchecked_position_is_closed_with_its_cause(
        self, graph: Neo4jRepository, checked: bool,  # noqa: FBT001
    ) -> None:
        entry = await _entry(graph, "a")
        if checked:
            await _position(graph, "main", entry)
        await _written_on(graph, entry, "main", "c1")
        await _sweep(graph)
        await graph.query(
            "CREATE (r:ClaimReviewRequest:Entity {fqn: $fqn, project_id: $pid, entry_fqn: $entry, "
            "line_fqn: $line, incarnation: '1', entry_hash: 'h1', code_signature: '', reasons: $reasons, "
            "status: 'pending', raised_at: '2026-10-07T17:00:00+00:00', not_before: '', "
            "event_at: '2026-10-07T17:00:00+00:00'})",
            fqn=f"{PID}::claim-review/standing-a", pid=PID, entry=entry,
            line=f"{PID}::branch/{REPO}/feat", reasons=[REASON_BORROWED],
        )

        await _sweep(graph)

        if checked:
            assert [_short(r) for r in await _requests(graph)] == [("a", "feat", (REASON_BORROWED,))]
        else:
            closed = await _requests(graph, "obsolete")
            assert [(_short(r)[0], r["cause"]) for r in closed] == [("a", CAUSE_BORROWED_NOT_A_CHANGE)]


@pytest.mark.requirement("R-KR-30")
class TestABranchThatOnlyLagsIsToldNotReviewed:
    """A branch whose last commit is older than the code a review checked the entry on cannot have
    changed that code since: its code differs because it lags. Its reader is told so by the label;
    once the branch moves past that code, review checks the entry there. Measured 2026-10-07: 254 of
    385 such requests on the stand stood on release branches cut weeks before the verdict's code."""

    async def _checked_on_main_then_feat_differs(self, graph: Neo4jRepository, feat_tip_at: str) -> str:
        entry = await _entry(graph, "a")
        check = await code_check_on_line(
            graph, project_id=PID, repo_id=REPO, branch="main", commit="c1", text="`f` adds one",
        )
        outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(kind="code_description", check=check, code_committed_at="2026-10-05T10:00:00Z"),
        )])
        assert not outcome.refused, outcome.refused
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            e=entry, f=f"{PID}::{F}",
        )
        await _feat_overlay(graph, "fp-feat")
        await graph.query(
            "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 's1', b.tip_committed_at = $at",
            b=f"{PID}::branch/{REPO}/feat", at=feat_tip_at,
        )
        return entry

    @pytest.mark.parametrize(
        ("feat_tip_at", "raised"),
        [("2026-09-16T09:20:00Z", []), ("2026-10-06T08:00:00Z", [("a", "feat", (REASON_BORROWED,))])],
        ids=["the-branch-lags-the-checked-code", "the-branch-moved-past-it"],
    )
    async def test_a_branch_is_asked_about_only_once_it_moved_past_the_checked_code(
        self, graph: Neo4jRepository, feat_tip_at: str, raised: list[tuple[str, str, tuple[str, ...]]],
    ) -> None:
        await self._checked_on_main_then_feat_differs(graph, feat_tip_at)

        report = await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == raised
        assert report.found == ({REASON_BORROWED: 1} if raised else {}), "found, not raised and closed"

    @pytest.mark.parametrize(
        ("feat_tip_at", "closed"),
        [("2026-09-16T09:20:00Z", True), ("2026-10-06T08:00:00Z", False)],
        ids=["lagging-is-closed", "moved-waits"],
    )
    async def test_a_standing_request_of_a_lagging_branch_is_closed_with_its_cause(
        self, graph: Neo4jRepository, feat_tip_at: str, closed: bool,  # noqa: FBT001
    ) -> None:
        entry = await self._checked_on_main_then_feat_differs(graph, feat_tip_at)
        await graph.query(
            "CREATE (r:ClaimReviewRequest:Entity {fqn: $fqn, project_id: $pid, entry_fqn: $entry, "
            "line_fqn: $line, incarnation: '1', entry_hash: 'h1', code_signature: 'old', reasons: $reasons, "
            "status: 'pending', raised_at: '2026-10-07T17:00:00+00:00', not_before: '', "
            "event_at: '2026-10-07T17:00:00+00:00'})",
            fqn=f"{PID}::claim-review/standing-a", pid=PID, entry=entry,
            line=f"{PID}::branch/{REPO}/feat", reasons=[REASON_BORROWED],
        )

        await _sweep(graph)

        # Moved: the sweep raises the same question anew, which sets the standing one aside — without
        # a cause, since it is not out of scope.
        causes = [r.get("cause") for r in await _requests(graph, "obsolete") if r["fqn"].endswith("standing-a")]
        assert (CAUSE_BORROWED_NOT_A_CHANGE in causes) is closed, causes


class TestBorrowedPositions:
    async def test_a_branch_that_changed_anchored_code_raises_a_review_on_the_branch(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            e=entry, f=f"{PID}::{F}",
        )
        await graph.upsert_node("File", f"{FEAT_OVERLAY}::file/ai-council/m.py", {
            "project_id": FEAT_OVERLAY, "path": "ai-council/m.py", "name": "m.py",
        })
        await _function(graph, FEAT_OVERLAY, "fp-feat")
        await _sweep(graph)
        assert await _requests(graph) == [], "a branch without a built overlay has no code to compare"

        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha="s1")
        await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [("a", "feat", (REASON_BORROWED,))]

    @pytest.mark.parametrize(
        ("base_after_merge", "expected"),
        [
            ("fp-resolved", [("a", "main", (REASON_BORROWED,))]),
            ("fp-feat", []),
        ],
        ids=["the-merge-changed-the-code", "the-merge-kept-the-branch-s-code"],
    )
    async def test_a_position_merged_into_main_is_checked_against_main_s_code(
        self, graph: Neo4jRepository, base_after_merge: str, expected: list[tuple[str, str, tuple[str, ...]]],
    ) -> None:
        """After the merge main reads the merged position; once the branch's overlay is gone and main is
        analysed again, main's own code decides. A merge that resolved a conflict differently is a
        review on main; one that kept the branch's code is not."""
        await graph.upsert_node("File", f"{FEAT_OVERLAY}::file/ai-council/m.py", {
            "project_id": FEAT_OVERLAY, "path": "ai-council/m.py", "name": "m.py",
        })
        await _function(graph, FEAT_OVERLAY, "fp-feat")
        entry = await _entry(graph, "a")
        await _position(graph, "feat", entry)
        await _sweep(graph)
        await record_merge(graph, project_id=PID, repo_id=REPO, source="feat", target="main")
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat", status="merged")
        await graph.query("MATCH (n:Entity {project_id: $o}) DETACH DELETE n", o=FEAT_OVERLAY)
        await _function(graph, PID, base_after_merge)

        await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == expected


@pytest.mark.requirement("R-KR-52")
class TestAProjectSwitchedOffRaisesNothing:
    """KC-2.18: a project whose knowledge review is switched off gets no requests while it is off,
    says so on its state, and after it is switched on the sweep sees what changed meanwhile — it
    compares states, not events, so nothing is lost by the pause."""

    async def _paused_state(self, repo: Neo4jRepository) -> object:
        rows = await repo.query(
            "MATCH (s:KnowledgeReviewState {project_id: $pid}) RETURN s.paused_at AS paused_at", pid=PID,
        )
        return rows[0]["paused_at"] if rows else "no state"

    async def test_a_move_while_off_raises_nothing_and_the_state_says_off(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "p")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph, paused=True)

        assert (report.paused, report.raised, await _ever_raised(graph)) == (True, 0, [])
        assert await self._paused_state(graph) is not None

    async def test_switched_on_again_the_move_made_while_off_is_raised(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "p")
        await _position(graph, "main", entry)
        await _sweep(graph, paused=True)
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [("p", "main", (REASON_CODE_CHANGED,))]
        assert (report.paused, await self._paused_state(graph)) == (False, None)


@pytest.mark.requirement("R-KR-49")
class TestWhatReviewSetAsideIsNotRaisedAgain:
    """An entry marked outdated, or replaced on its line, is not reviewed again there until its text
    changes: its code moving on does not make an outdated entry less outdated."""

    async def test_an_outdated_entry_s_code_moving_again_raises_nothing(self, graph: Neo4jRepository) -> None:
        outdated, holds = await _entry(graph, "outdated"), await _entry(graph, "holds")
        await _position(graph, "main", outdated, outdated=True)
        await _position(graph, "main", holds)
        await _function(graph, PID, "fp-new")

        await _sweep(graph)

        assert [_short(r) for r in await _requests(graph)] == [("holds", "main", (REASON_CODE_CHANGED,))], (
            "control: the entry that holds is asked about its moved code"
        )

    async def test_an_edit_of_the_text_makes_it_reviewable_again(self, graph: Neo4jRepository) -> None:
        outdated = await _entry(graph, "outdated")
        await _position(graph, "main", outdated, outdated=True)
        await _edit(graph, outdated, "h2")
        await _function(graph, PID, "fp-new")

        await _sweep(graph)

        [request] = await _requests(graph)
        assert (_short(request), request["entry_hash"]) == (("outdated", "main", (REASON_CODE_CHANGED,)), "h2")

    async def test_an_entry_replaced_on_its_line_is_not_raised(self, graph: Neo4jRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        replaced = await _position(graph, "main", old)
        outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=new, entry_hash_read="h1",
            content=ClaimContent(kind="", check=CodeCheck(commit="")),
            supersedes=(Supersession(replaced, "c1"),),
        )])
        assert not outcome.refused, outcome.refused
        await _function(graph, PID, "fp-new")

        assert (await _sweep(graph)).found == {}

    async def test_a_standing_request_about_an_entry_set_aside_since_is_closed(
        self, graph: Neo4jRepository,
    ) -> None:
        """A request raised before the mark is closed by the next sweep with its cause."""
        outdated = await _entry(graph, "outdated")
        await _position(graph, "main", outdated, outdated=True)
        await _standing(graph, outdated, REASON_CODE_CHANGED)

        report = await _sweep(graph)

        [closed] = await _requests(graph, "obsolete")
        assert (_short(closed)[0], closed["cause"]) == ("outdated", CAUSE_DISMISSED)
        assert report.closed == 1


G = "python_function/m.g"
CARRY_AT = "2026-10-22T08:00:00+00:00"


async def _read_position(repo: Neo4jRepository, entry: str, **content: Any) -> str:  # noqa: ANN401
    """A code verdict on main at ``c1`` that READ ``g`` and quoted it — over code holding ``f`` and
    ``g``; ``f`` is code its entry names that the verdict did not read."""
    await repo.upsert_node("Function", f"{PID}::{G}", {
        "project_id": PID, "name": "g", "file_path": "ai-council/m.py", "ast_fingerprint": "fp-g",
    })
    await _main_at(repo, "c1", "2026-10-21T10:00:00+00:00")
    check = await code_check_on_line(
        repo, project_id=PID, repo_id=REPO, branch="main", commit="c1", text="`f` and `g` add one",
    )
    assert set(check.fingerprints) == {F, G}
    fields: dict[str, Any] = {
        "kind": "code_description", "check": check, "code_committed_at": "2026-10-21T10:00:00+00:00",
        "written_at": "2026-10-20T00:00:00+00:00", "checked_whole": True, "checked_symbols": (G,),
        "grounds": (Ground("code", "m.py", "def g(x):"),), **content,
    }
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(**fields),
        provenance=Provenance(review_run="run-1", model="claude-x"), tier="agent",
    )])
    assert not outcome.refused, outcome.refused
    return outcome.applied[0].claim_fqn


async def _moved_outside(repo: Neo4jRepository) -> None:
    """``f`` — the code the verdict did not read — moved, at commit ``c2``."""
    await _function(repo, PID, "fp-new")
    await _main_at(repo, "c2", CARRY_AT)


async def _offered(repo: Neo4jRepository) -> list[dict[str, Any]]:
    return [r for r in await _requests(repo) if r.get("carry")]


async def _carry_all(
    repo: Neo4jRepository, *, found: bool = True, why: str = "", changed: tuple[str, ...] = ("ai-council/m.py",),
) -> Any:  # noqa: ANN401
    """The pass's last two steps, as the orchestrator runs them: git confirms the raises (``changed`` —
    what git says moved between the two commits, by default the file the shift is in), then the carry
    reads the quotes of the candidates git confirmed (KR-17)."""
    await _confirm(repo, *changed)
    candidates, standing = await list_carry_candidates(repo, project_id=PID)
    assert standing == 0
    return await carry_claim_reviews(
        repo, project_id=PID, findings=[CarryFinding(c.request_fqn, found, why) for c in candidates],
    ), candidates


class TestAVerdictIsCarried:
    """KR-12: a code verdict holds while what it read holds. A shift of its position's code outside
    the symbols it read is offered to the carry; with its quotes found at the new commit (the
    orchestrator's finding), the verdict is written there with no model and the request closes.

    WHAT TURNS THIS RED: a shift of a read symbol offered; a carry that does not move the position, or
    moves its mark; a carried request left pending (the model asked anyway); a second sweep raising the
    carried state again; a refusal that closes the request; a carry over an edited entry; holdouts
    never held out, or their answers never compared; a disagreeing window not pausing the carry.
    """

    async def _candidate(self, graph: Neo4jRepository, name: str = "a") -> tuple[str, str]:
        """An entry whose read position's code moved outside what it read, swept until its request is
        offered as a CANDIDATE (one in ten is a holdout instead — that name is skipped)."""
        for i in range(30):
            entry = await _entry(graph, f"{name}{i}")
            claim = await _read_position(graph, entry)
            await _moved_outside(graph)
            await _sweep(graph)
            offered = {r["entry_fqn"]: r for r in await _offered(graph)}
            if offered.get(entry, {}).get("carry") == CARRY_CANDIDATE:
                return entry, claim
            # A holdout: this entry is set aside whole — its request, position and journal — and the
            # next name is tried. Only its own nodes: a test's prepared holdout window stays.
            for label in ("ClaimReviewRequest", "KnowledgeClaim", "ClaimDelta"):
                await graph.query(f"MATCH (n:{label} {{entry_fqn: $e}}) DETACH DELETE n", e=entry)
            await _function(graph, PID, "fp-base")
        raise AssertionError("no candidate among thirty entries — the holdout share is wrong")

    async def test_a_shift_outside_what_the_verdict_read_is_offered_with_what_the_carry_reads(
        self, graph: Neo4jRepository,
    ) -> None:
        entry, _ = await self._candidate(graph)

        [request] = await _offered(graph)
        assert (request["entry_fqn"], request["carry"], request["carry_sha"], request["carry_prev_holds"]) == (
            entry, CARRY_CANDIDATE, "c2", "true",
        )
        await _confirm(graph, M_PY)  # git says m.py changed: the carry reads only what git confirmed (KR-17)
        [candidate], standing = await list_carry_candidates(graph, project_id=PID)
        assert (candidate.request_fqn, candidate.sha, candidate.branch, standing) == (request["fqn"], "c2", "main", 0)
        assert candidate.grounds == (Ground("code", "m.py", "def g(x):"),)
        assert candidate.files == ("ai-council/m.py",), "the file of the symbol the verdict read"

    async def test_a_carry_writes_the_verdict_on_the_new_commit_and_closes_the_request(
        self, graph: Neo4jRepository,
    ) -> None:
        entry, claim_fqn = await self._candidate(graph)
        [before] = await graph.query("MATCH (c:KnowledgeClaim {fqn: $f}) RETURN properties(c) AS c", f=claim_fqn)

        report, [candidate] = await _carry_all(graph)

        assert (report.carried, report.refused, report.stale) == (1, 0, 0)
        [after] = await graph.query("MATCH (c:KnowledgeClaim {fqn: $f}) RETURN properties(c) AS c", f=claim_fqn)
        position = stored_claim(after["c"], f"{PID}::branch/{REPO}/main")
        assert position.check.commit == "c2" and position.state_hash != before["c"]["state_hash"]
        assert dict(position.check.fingerprints) == {F: "fp-new", G: "fp-g"}
        assert (position.outdated, position.checked_symbols, position.provenance.model) == (False, (G,), "claude-x")
        line = await fingerprints_on_line(graph, project_id=PID, repo_id=REPO, branch="main", identities=[F, G])
        assert label_for(ReaderClaim(entry, "current", position), line).kind == "verified_on_code"
        [delta] = await graph.query(
            "MATCH (d:ClaimDelta {claim_fqn: $f}) WHERE d.tier = $tier RETURN properties(d) AS d",
            f=claim_fqn, tier=TIER_CARRY,
        )
        assert delta["d"]["request_fqn"] == candidate.request_fqn
        assert json.loads(delta["d"]["verdict"]) == {"carried": {
            "from": "c1", "to": "c2", "moved_outside": [F], "grounds_found": 1,
        }}
        [closed] = await _requests(graph, "obsolete")
        assert (closed["cause"], closed["carry"], closed["carry_delta"]) == (
            CAUSE_CARRIED, CARRY_CARRIED, delta["d"]["fqn"],
        )

    async def test_the_sweep_after_a_carry_raises_nothing(self, graph: Neo4jRepository) -> None:
        await self._candidate(graph)
        await _carry_all(graph)

        report = await _sweep(graph)

        assert (report.found, await _requests(graph)) == ({}, [])

    async def test_a_quote_not_found_leaves_the_request_to_the_model_with_why(self, graph: Neo4jRepository) -> None:
        entry, _ = await self._candidate(graph)

        report, _ = await _carry_all(graph, found=False, why="code 'm.py': `def g(x):` is not there")

        assert (report.carried, report.refused) == (0, 1)
        [request] = await _requests(graph)
        assert (request["carry"], request["carry_refused"]) == (CARRY_REFUSED, "code 'm.py': `def g(x):` is not there")
        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="run-x", limit=5, lease_for=timedelta(minutes=30),
            now=datetime.now(UTC) + CODE_QUIET + timedelta(hours=1),
        )
        assert [item.entry_fqn for item in lease.items] == [entry], "the model takes it as any other"

    async def test_an_entry_edited_before_the_carry_is_refused(self, graph: Neo4jRepository) -> None:
        entry, claim_fqn = await self._candidate(graph)
        [before] = await graph.query("MATCH (c:KnowledgeClaim {fqn: $f}) RETURN c.state_hash AS h", f=claim_fqn)
        await _edit(graph, entry, "h2")

        report, _ = await _carry_all(graph)

        assert (report.carried, report.refused) == (0, 1)
        [request] = await _requests(graph)
        assert request["carry"] == CARRY_REFUSED and "entry_changed" in request["carry_refused"]
        [after] = await graph.query("MATCH (c:KnowledgeClaim {fqn: $f}) RETURN c.state_hash AS h", f=claim_fqn)
        assert after["h"] == before["h"], "nothing written"

    async def test_a_verdict_written_between_the_read_and_the_carry_is_not_overwritten(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Compare-and-set on the position: a verdict applied after the carry read the position wins,
        and the carry is refused rather than written over it."""
        entry, claim_fqn = await self._candidate(graph)
        real = claim_carrying.apply_claim_delta

        async def a_verdict_lands_first(repo: Neo4jRepository, **kwargs: Any) -> Any:  # noqa: ANN401
            [row] = await repo.query("MATCH (c:KnowledgeClaim {fqn: $f}) RETURN c.state_hash AS h", f=claim_fqn)
            check = await code_check_on_line(
                repo, project_id=PID, repo_id=REPO, branch="main", commit="c2", text="`g` adds one",
            )
            landed = await real(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
                op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read=str(row["h"]),
                content=ClaimContent(kind="code_description", check=check),
                provenance=Provenance(review_run="run-2", model="claude-y"), tier="agent",
            )])
            assert landed.applied, landed.refused
            return await real(repo, **kwargs)

        monkeypatch.setattr(claim_carrying, "apply_claim_delta", a_verdict_lands_first)

        report, _ = await _carry_all(graph)

        assert (report.carried, report.refused) == (0, 1)
        [request] = await _requests(graph)
        assert request["carry"] == CARRY_REFUSED and REFUSED_CLAIM_CHANGED in request["carry_refused"]
        [kept] = await graph.query("MATCH (c:KnowledgeClaim {fqn: $f}) RETURN c.review_run AS run", f=claim_fqn)
        assert kept["run"] == "run-2", "the verdict that landed first stands"

    async def test_a_line_that_moved_on_since_the_offer_is_stale(self, graph: Neo4jRepository) -> None:
        await self._candidate(graph)
        await _main_at(graph, "c3", "2026-10-22T09:00:00+00:00")

        report, _ = await _carry_all(graph)

        assert (report.carried, report.refused, report.stale) == (0, 0, 1)
        [request] = await _requests(graph)
        assert request["carry"] == CARRY_CANDIDATE, "untouched: the next pass raises the new state"

    async def test_a_shift_of_what_the_verdict_read_is_not_offered(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _read_position(graph, entry)
        await graph.upsert_node("Function", f"{PID}::{G}", {
            "project_id": PID, "name": "g", "file_path": "ai-council/m.py", "ast_fingerprint": "fp-g2",
        })
        await _main_at(graph, "c2", CARRY_AT)

        await _sweep(graph)

        [request] = await _requests(graph)
        assert (_short(request), request.get("carry")) == (("a", "main", (REASON_CODE_CHANGED,)), None)

    async def test_one_shift_in_ten_is_held_out_and_its_answer_compared(self, graph: Neo4jRepository) -> None:
        entries = [await _entry(graph, f"h{i}") for i in range(30)]
        for entry in entries:
            await _read_position(graph, entry)
        await _moved_outside(graph)

        report = await _sweep(graph)

        offered = await _offered(graph)
        held = [r for r in offered if r["carry"] == CARRY_HOLDOUT]
        assert held and len(offered) == 30
        assert (report.carry_holdouts, report.carry_candidates) == (len(held), 30 - len(held))
        await _answer(graph, held[0]["fqn"], "yes")
        await _answer(graph, held[1]["fqn"], "no") if len(held) > 1 else None
        rows = {r["fqn"]: r for r in await _requests(graph, "answered")}
        assert (rows[held[0]["fqn"]]["still_holds"], rows[held[0]["fqn"]]["carry_agreed"]) == ("yes", "true")
        if len(held) > 1:
            assert rows[held[1]["fqn"]]["carry_agreed"] == "false"

    @pytest.mark.parametrize(("prev", "said", "agreed"), [
        ("true", "yes", "true"), ("true", "no", "false"), ("false", "no", "true"), ("false", "yes", "false"),
        ("true", "not_checkable", None),
    ])
    async def test_a_holdout_s_answer_is_compared_with_the_verdict_it_held_out(
        self, graph: Neo4jRepository, prev: str, said: str, agreed: str | None,
    ) -> None:
        entry = await _entry(graph, "a")
        fqn = await _standing(graph, entry, REASON_CODE_CHANGED)
        await graph.query(
            "MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.carry = $h, r.carry_prev_holds = $p, r.not_before = ''",
            f=fqn, h=CARRY_HOLDOUT, p=prev,
        )

        await _answer(graph, fqn, said)

        [row] = await _requests(graph, "answered")
        assert row.get("carry_agreed") == agreed
        assert row.get("still_holds") == ("" if said == "not_checkable" else said)

    async def test_a_disagreeing_window_pauses_the_carry_and_the_panel_says_so(self, graph: Neo4jRepository) -> None:
        await _holdouts(graph, answered=40, agreed=35)
        entry = await _entry(graph, "a")
        await _read_position(graph, entry)
        await _moved_outside(graph)

        report = await _sweep(graph)

        assert (report.carry_paused, report.carry_answered, report.carry_agreed) == (True, 40, 35)
        assert await _offered(graph) == [], "on a pause the shift goes to the model, as before KR-12"
        assert (await carry_agreements(graph, [PID]))[PID] == CarryAgreement(answered=40, agreed=35)
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.carry_paused, health.carry_agreement) == (True, 35 / 40)

    async def test_an_agreeing_window_carries(self, graph: Neo4jRepository) -> None:
        await _holdouts(graph, answered=40, agreed=36)
        await self._candidate(graph)

        report, _ = await _carry_all(graph)

        assert report.carried == 1
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.carried, health.carry_paused, health.carry_agreement) == (1, False, 0.9)


async def _answer(repo: Neo4jRepository, fqn: str, still_holds: str) -> None:
    """The run's answer to one request, recorded the way a run records it."""
    await repo.query(
        "MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.status = 'leased', r.lease_run = 'run-h'", f=fqn,
    )
    report = await record_claim_review_outcomes(repo, project_id=PID, run_id="run-h", outcomes=[ReviewOutcome(
        request_fqn=fqn, kind=OUTCOME_ANSWERED,
        answer_json=json.dumps({"still_holds": still_holds, "kind": "code_description"}),
        model="claude-x", answered_by=("claude-x",), reviewed_hash="h1", checked_sha="c2", tier="short",
    )])
    assert report.answered == 1


async def _holdouts(repo: Neo4jRepository, *, answered: int, agreed: int) -> None:
    """``answered`` holdouts of the project already compared, ``agreed`` of them agreeing — newest last."""
    await repo.query(
        "UNWIND range(1, $n) AS i CREATE (r:ClaimReviewRequest {fqn: $pid + '::claim-review/held-' + toString(i), "
        "project_id: $pid, status: 'answered', application: '', carry: $holdout, "
        "answered_at: '2026-10-21T' + toString(10 + i % 10) + ':00:00Z', "
        "carry_agreed: CASE WHEN i <= $agreed THEN 'true' ELSE 'false' END})",
        n=answered, agreed=agreed, pid=PID, holdout=CARRY_HOLDOUT,
    )


# ---------------------------------------------------------------------------
# The symbol a quote lies in joins the check (KR-13)
# ---------------------------------------------------------------------------

QK, QG = "python_class/m.K", "python_function/m.K.g"
CONF = "file/ai-council/conf/nginx.conf"
QUOTED_AT = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)


async def _contains(repo: Neo4jRepository, parent: str, child: str, edge: str = "DEFINES") -> None:
    await repo.query(
        f"MATCH (a:Entity {{fqn: $a}}) MATCH (b:Entity {{fqn: $b}}) MERGE (a)-[:{edge}]->(b)",
        a=f"{PID}::{parent}", b=f"{PID}::{child}",
    )


async def _quoted_world(repo: Neo4jRepository) -> None:
    """``ai-council/m.py`` holds ``f`` (1-3), the module level (4) and class ``K`` (5-20) with its method
    ``g`` (8-12); ``ai-council/sub/m.py`` is another file whose path ends the same, holding ``f2`` on
    every line; ``conf/nginx.conf`` is a file no parser reads, measured whole. The repository's root is
    a directory the graph records as one. Main stands on ``c1``."""
    await repo.upsert_node("Directory", f"{PID}::directory/ai-council", {
        "project_id": PID, "path": "ai-council", "name": "ai-council", "is_repository": "true",
    })
    # Every text file carries the fingerprint of its whole text, a parsed one too (KC-2.22,
    # `l1_structure.filesystem`); only a file no parser reads also carries `content_fingerprint`.
    await repo.upsert_node("File", f"{PID}::file/ai-council/m.py", {"project_id": PID, "file_fingerprint": "fp-m-file"})
    for identity, label, start, end in (
        (F, "Function", 1, 3), (QK, "Class", 5, 20), (QG, "Function", 8, 12),
    ):
        await repo.upsert_node(label, f"{PID}::{identity}", {
            "project_id": PID, "name": identity.rsplit(".", 1)[-1], "file_path": "ai-council/m.py",
            "ast_fingerprint": f"fp-{identity}", "start_line": start, "end_line": end,
        })
    await _contains(repo, "file/ai-council/m.py", F)
    await _contains(repo, "file/ai-council/m.py", QK)
    await _contains(repo, QK, QG, "HAS_METHOD")
    await repo.upsert_node("File", f"{PID}::file/ai-council/sub/m.py", {
        "project_id": PID, "path": "ai-council/sub/m.py", "name": "m.py", "file_fingerprint": "fp-sub-m-file",
    })
    await repo.upsert_node("Function", f"{PID}::python_function/sub.m.f2", {
        "project_id": PID, "name": "f2", "file_path": "ai-council/sub/m.py", "ast_fingerprint": "fp-f2",
        "start_line": 1, "end_line": 50,
    })
    await _contains(repo, "file/ai-council/sub/m.py", "python_function/sub.m.f2")
    await repo.upsert_node("File", f"{PID}::{CONF}", {
        "project_id": PID, "path": "ai-council/conf/nginx.conf", "name": "nginx.conf",
        "content_fingerprint": "fp-conf", "file_fingerprint": "fp-conf",
    })
    await _main_at(repo, "c1", "2026-10-22T08:00:00+00:00")


def _placed(quote: str, file: str, line: int) -> dict[str, Any]:
    """A ground as the worker stores it after KR-13: the reviewer's three keys and where it lies."""
    return {"source": "code", "ref": file, "quote": quote, "file": file, "line": line}


async def _quoted_verdict(
    repo: Neo4jRepository, entry: str, grounds: list[dict[str, Any]], *, checked: tuple[str, ...] = ("f",),
) -> str:
    """A code verdict down the producer's road — raised, leased, answered with ``grounds``, recorded,
    its code captured on ``c1``, applied — that names ``checked`` as what it read."""
    spec = RequestSpec(
        entry_fqn=entry, line_fqn=f"{PID}::branch/{REPO}/main", incarnation="1", entry_hash="h1",
        code_signature="sig-q", reasons=(REASON_CODE_CHANGED,), not_before=QUOTED_AT.isoformat(),
    )
    await _raise(repo, PID, [spec], QUOTED_AT.isoformat())
    fqn = request_fqn(PID, spec)
    lease = await lease_claim_reviews(
        repo, project_id=PID, run_id="run-q", limit=10, lease_for=timedelta(minutes=30),
        now=QUOTED_AT + timedelta(minutes=1),
    )
    assert fqn in {item.request_fqn for item in lease.items}, "the request was leased"
    answer = {
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description", "still_holds": "yes",
        "divergence": "", "relation": "", "what": "", "checked_symbols": list(checked), "grounds": grounds,
        "form": "code", "entry_fqn": entry, "other_entry_fqn": "",
    }
    await record_claim_review_outcomes(
        repo, project_id=PID, run_id="run-q", now=QUOTED_AT + timedelta(minutes=2), outcomes=[ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json=json.dumps(answer, sort_keys=True),
            model="sonnet", answered_by=("claude-sonnet-5",), reviewed_hash="h1", checked_sha=lease.checkout_sha,
            checked_committed_at="2026-10-22T08:00:00+00:00", passes=1, first_answered_by=("claude-sonnet-5",),
            prompt_identity="kr-1", tier="agent",
        )],
    )
    await capture_code_checks(repo, project_id=PID, request_fqns=[fqn])
    report = await apply_answered_reviews(repo, project_id=PID, request_fqns=[fqn])
    assert report.states[fqn][0] == "applied", report.states
    return fqn


async def _claim_of(repo: Neo4jRepository, entry: str) -> Any:  # noqa: ANN401
    [row] = await repo.query(
        "MATCH (c:KnowledgeClaim {entry_fqn: $e}) RETURN properties(c) AS c", e=entry,
    )
    return stored_claim(row["c"], f"{PID}::branch/{REPO}/main")


@pytest.mark.requirement("R-KR-02")
class TestAQuotedSymbolJoinsTheCheck:
    """KR-13: the symbol a verdict quoted is in the check its position is given, beside the code its
    entry names and the symbols the reviewer named — so the sweep sees the code the verdict stands on
    move, and the carry (KR-12) answers that move when the quote is still there.

    WHAT TURNS THIS RED: the quoted symbol left out of the check; it replacing the check instead of
    joining it; it counted among what the verdict read; the widest symbol named instead of the
    narrowest; a path resolved without the project's repository roots (``m.py`` is then two files and
    names nothing); the module level of a parsed file guessed instead of counted; a file measured whole
    not named.
    """

    async def test_the_symbol_a_quote_lies_in_joins_the_check_beside_what_the_verdict_read(
        self, graph: Neo4jRepository,
    ) -> None:
        await _quoted_world(graph)
        entry = await _entry(graph, "q")

        fqn = await _quoted_verdict(graph, entry, [
            _placed("def f():", "m.py", 2),
            _placed("return self.total", "m.py", 10),
            _placed("proxy_read_timeout 600s;", "conf/nginx.conf", 3),
            _placed("TOTAL = 1", "m.py", 4),
            {"source": "entry", "ref": "", "quote": "q"},
        ])

        [request] = await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=fqn)
        assert set(json.loads(request["r"]["checked_fingerprints"])) == {F, QG, CONF}, (
            "f by its name, g — not its class K — by the quote, the conf file whole"
        )
        assert request["r"]["grounds_unanchored"] == 1, "the module level of m.py is counted, not guessed"
        claim = await _claim_of(graph, entry)
        assert dict(claim.check.fingerprints) == {F: f"fp-{F}", QG: f"fp-{QG}", CONF: "fp-conf"}
        assert claim.checked_symbols == (F,), "what the verdict read stays what the reviewer named"

    async def test_a_verdict_whose_grounds_carry_no_place_is_checked_as_before(
        self, graph: Neo4jRepository,
    ) -> None:
        """A verdict recorded by a worker older than KR-13."""
        await _quoted_world(graph)
        entry = await _entry(graph, "q")

        fqn = await _quoted_verdict(graph, entry, [{"source": "code", "ref": "m.py:10", "quote": "return self.total"}])

        [request] = await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=fqn)
        assert set(json.loads(request["r"]["checked_fingerprints"])) == {F}
        assert request["r"]["grounds_unanchored"] == 0

    async def test_the_quoted_symbol_moving_raises_a_review_the_carry_may_answer(
        self, graph: Neo4jRepository,
    ) -> None:
        """Before KR-13 nothing was raised here: ``g`` was in no check. Now its move is seen — and since
        the reviewer did not READ ``g`` but quoted it, the shift is offered to the carry (KR-12), which
        moves the verdict without a model while the quote is still in the code."""
        await _quoted_world(graph)
        entry = await _entry(graph, "q")
        await _quoted_verdict(graph, entry, [_placed("return self.total", "m.py", 10)])
        await graph.upsert_node("Function", f"{PID}::{QG}", {"project_id": PID, "ast_fingerprint": "fp-g-moved"})
        await _main_at(graph, "c2", CARRY_AT)

        await _sweep(graph)

        [request] = await _requests(graph)
        assert _short(request) == ("q", "main", (REASON_CODE_CHANGED,))
        assert request.get("carry") in (CARRY_CANDIDATE, CARRY_HOLDOUT), "a quoted, unread symbol is the carry's"

    async def test_a_named_symbol_moving_is_the_model_s_to_answer(self, graph: Neo4jRepository) -> None:
        """The other half of the split: the reviewer READ ``g`` — named it — so its move is a fact of the
        verdict that moved, and the model is asked."""
        await _quoted_world(graph)
        entry = await _entry(graph, "q")
        await _quoted_verdict(graph, entry, [_placed("return self.total", "m.py", 10)], checked=("f", "g"))
        await graph.upsert_node("Function", f"{PID}::{QG}", {"project_id": PID, "ast_fingerprint": "fp-g-moved"})
        await _main_at(graph, "c2", CARRY_AT)

        await _sweep(graph)

        [request] = await _requests(graph)
        assert (_short(request), request.get("carry")) == (("q", "main", (REASON_CODE_CHANGED,)), None)

    async def test_a_path_two_repositories_hold_alike_names_nothing(self, graph: Neo4jRepository) -> None:
        await _quoted_world(graph)
        await graph.upsert_node("Directory", f"{PID}::directory/other", {
            "project_id": PID, "path": "other", "name": "other", "is_repository": "true",
        })
        await graph.upsert_node("File", f"{PID}::file/other/m.py", {
            "project_id": PID, "path": "other/m.py", "name": "m.py",
        })
        entry = await _entry(graph, "q")

        fqn = await _quoted_verdict(graph, entry, [_placed("return self.total", "m.py", 10)])

        [request] = await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=fqn)
        assert (set(json.loads(request["r"]["checked_fingerprints"])), request["r"]["grounds_unanchored"]) == ({F}, 1)


# ---------------------------------------------------------------------------
# A verdict recorded after its line moved on is completed, not thrown away (KR-14)
# ---------------------------------------------------------------------------

QH = "python_function/n.h"
N_PY = "ai-council/n.py"


async def _documented_h(repo: Neo4jRepository, entry: str) -> None:
    """``ai-council/n.py`` holds ``h``, and the entry is bound to it — code the entry names that no
    reviewer names back."""
    await repo.upsert_node("File", f"{PID}::file/{N_PY}", {"project_id": PID, "path": N_PY, "name": "n.py"})
    await repo.upsert_node("Function", f"{PID}::{QH}", {
        "project_id": PID, "name": "h", "file_path": N_PY, "ast_fingerprint": "fp-h", "start_line": 1, "end_line": 5,
    })
    await _contains(repo, f"file/{N_PY}", QH)
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}) MATCH (h:Function {fqn: $h}) MERGE (k)-[:DOCUMENTS]->(h)",
        k=entry, h=f"{PID}::{QH}",
    )


async def _answered_after_the_line_moved(repo: Neo4jRepository, entry: str) -> str:
    """A verdict down the producer's road that the line outran: checked on ``c0``, ``f`` moves at ``c1``
    and the sweep raises the review; the run leases it on ``c1``; the line moves on to ``c2`` (``n.py``
    touched, ``h`` itself not) before the answer is recorded — so its code is captured unknown."""
    await _quoted_verdict(repo, entry, [_placed("return self.total", "m.py", 10)])
    await _function(repo, PID, "fp-f-at-c1")
    await _main_at(repo, "c1", "2026-10-22T15:17:00+00:00")
    await _sweep(repo)
    [raised] = await _requests(repo)
    lease = await lease_claim_reviews(
        repo, project_id=PID, run_id="run-late", limit=10, lease_for=timedelta(minutes=30),
        now=datetime.now(UTC) + CODE_QUIET + timedelta(hours=1),
    )
    assert [i.request_fqn for i in lease.items] == [raised["fqn"]] and lease.checkout_sha == "c1"
    await _main_at(repo, "c2", "2026-10-22T18:12:50+00:00")
    answer = {
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description", "still_holds": "yes",
        "divergence": "", "relation": "", "what": "", "checked_symbols": ["f"],
        "grounds": [_placed("return self.total", "m.py", 10)], "form": "code", "entry_fqn": entry,
        "other_entry_fqn": "",
    }
    await record_claim_review_outcomes(repo, project_id=PID, run_id="run-late", outcomes=[ReviewOutcome(
        request_fqn=raised["fqn"], kind=OUTCOME_ANSWERED, answer_json=json.dumps(answer, sort_keys=True),
        model="sonnet", answered_by=("claude-sonnet-5",), reviewed_hash="h1", checked_sha="c1",
        checked_committed_at="2026-10-22T15:17:00+00:00", passes=1, first_answered_by=("claude-sonnet-5",),
        prompt_identity="kr-1", tier="agent",
    )])
    await capture_code_checks(repo, project_id=PID, request_fqns=[raised["fqn"]])
    report = await apply_answered_reviews(repo, project_id=PID, request_fqns=[raised["fqn"]])
    assert report.states[raised["fqn"]][0] == "applied", report.states
    return str(raised["fqn"])


#: The live count the health ran until KR-37 (`claim-review-queue:checks-pending`), kept here as an
#: independent probe of the number a pass writes: the same predicate, over every project's active lines.
LIVE_COUNT_PROBE = """
MATCH (b:Branch {status: 'active'})<-[on:CLAIMED_ON]-(claim:KnowledgeClaim)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1') AND coalesce(claim.archived_at, '') = ''
  AND claim.verified_fingerprints CONTAINS ': ""'
RETURN claim.project_id AS project_id, count(DISTINCT claim) AS pending
"""
#: A project of the installation beside the world's, whose sweep never ran.
OTHER_PID = "37373737-0000-4000-8000-000000000037"


async def _another_project_s_unknown_position(repo: Neo4jRepository) -> None:
    """A position of another project naming code nobody compared, on that project's active line — what the
    live count read and no pass of this project counts."""
    line = f"{OTHER_PID}::branch/r/main"
    await repo.upsert_node(
        "Branch", line, {"project_id": OTHER_PID, "repo_id": "r", "name": "main", "status": "active"},
    )
    await repo.upsert_node("KnowledgeClaim", f"{OTHER_PID}::claim/x", {
        "project_id": OTHER_PID, "archived_at": "", "verified_fingerprints": json.dumps({"python_function/x.f": ""}),
    })
    await repo.query(
        "MATCH (c:KnowledgeClaim {fqn: $c}) MATCH (b:Branch {fqn: $b}) MERGE (c)-[:CLAIMED_ON {incarnation: '1'}]->(b)",
        c=f"{OTHER_PID}::claim/x", b=line,
    )


async def _complete(repo: Neo4jRepository, *changed: str) -> MeasureReport:
    """The orchestrator's half, stood in: git says ``changed`` moved between the two commits."""
    pending, standing = await list_pending_checks(repo, project_id=PID)
    assert standing == 0
    return await complete_pending_checks(repo, project_id=PID, findings=[
        CheckFinding(p.claim_fqn, p.from_sha, p.to_sha, changed_paths=tuple(changed)) for p in pending
    ])


async def _label_on_main(repo: Neo4jRepository, entry: str) -> Any:  # noqa: ANN401
    claim = await _claim_of(repo, entry)
    line = await fingerprints_on_line(
        repo, project_id=PID, repo_id=REPO, branch="main", identities=list(claim.check.fingerprints),
    )
    return label_for(ReaderClaim(entry, "current", claim), line)


@pytest.mark.requirement("R-KR-13", "R-KR-30")
class TestAVerdictOutlivesTheCommit:
    """KR-14: a verdict the line outran keeps what it established. The sweep completes its check from
    git — a file that did not change between the two commits holds the same symbols at both — and what
    stays unknown is raised as a state of its own, which the carry (KR-12) answers while nothing the
    verdict read is in it.

    WHAT TURNS THIS RED: no completion (the position names its code unknown for good, and the reader is
    told it moved); a symbol in a changed file measured; the commit moved to F; the remainder raised
    under the answered request's key (``already``, nothing raised); an unknown identity glued to an
    unmeasured one (the remainder never raised); a decision's position not completed.
    """

    async def _late(self, graph: Neo4jRepository, name: str = "q") -> tuple[str, str]:
        await _quoted_world(graph)
        entry = await _entry(graph, name)
        await _documented_h(graph, entry)
        return entry, await _answered_after_the_line_moved(graph, entry)

    async def test_a_verdict_recorded_after_the_line_moved_names_its_code_unknown_and_is_listed(
        self, graph: Neo4jRepository,
    ) -> None:
        entry, _ = await self._late(graph)

        claim = await _claim_of(graph, entry)
        assert (claim.check.commit, dict(claim.check.fingerprints)) == ("c1", {F: "", QH: ""})
        label = await _label_on_main(graph, entry)
        assert (label.kind, label.pending, label.differs) == ("check_pending", (F, QH), ()), (
            "unknown is not «the code moved»"
        )
        [pending], standing = await list_pending_checks(graph, project_id=PID)
        assert (pending.claim_fqn, pending.from_sha, pending.to_sha, pending.branch, standing) == (
            claim.fqn, "c1", "c2", "main", 0,
        )

    async def test_nothing_changed_in_between_completes_the_check_and_the_sweep_raises_nothing(
        self, graph: Neo4jRepository,
    ) -> None:
        entry, answered = await self._late(graph)
        before = await _claim_of(graph, entry)

        report = await _complete(graph)

        assert (report.measured, report.still_pending, report.stale, report.unreadable) == (1, 0, 0, 0)
        claim = await _claim_of(graph, entry)
        assert claim.check.commit == "c1", "the fingerprints hold at c1 and c2 alike; the check stays at c1"
        assert dict(claim.check.fingerprints) == {F: "fp-f-at-c1", QH: "fp-h", QG: f"fp-{QG}"}, (
            "f and h measured, and the quote placed at c2 in g — its file did not change"
        )
        assert (claim.checked_symbols, claim.provenance.model, claim.state_hash != before.state_hash) == (
            (F,), before.provenance.model, True,
        )
        [delta] = await graph.query(
            "MATCH (d:ClaimDelta {claim_fqn: $f}) WHERE d.tier = $t RETURN properties(d) AS d", f=claim.fqn,
            t=TIER_MEASURED,
        )
        assert delta["d"]["request_fqn"] == answered
        assert json.loads(delta["d"]["verdict"])["measured"]["to"] == "c2"
        [request] = await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=answered)
        assert request["r"]["grounds_unanchored"] == 0, "the quote counted unplaced off the commit is placed now"
        assert (await _label_on_main(graph, entry)).kind == "verified_on_code"
        await _sweep(graph)
        assert await _requests(graph) == [], "the state answered is the state now"

    async def test_the_rest_in_a_changed_file_is_raised_and_carried_without_a_model(
        self, graph: Neo4jRepository,
    ) -> None:
        """``n.py`` changed between c1 and c2 — ``h`` itself did not. Keyed by the line's code alone, the
        remainder is the very state the answered request was raised on («already»): nothing raised, the
        position pending for good. Spelled unknown, it is a state of its own, offered to the carry."""
        for i in range(30):
            entry, _ = await self._late(graph, f"q{i}")
            report = await _complete(graph, N_PY)
            assert (report.measured, report.still_pending) == (1, 1)
            claim = await _claim_of(graph, entry)
            assert dict(claim.check.fingerprints) == {F: "fp-f-at-c1", QH: "", QG: f"fp-{QG}"}
            assert (await _label_on_main(graph, entry)).kind == "check_pending"

            sweep = await _sweep(graph)

            assert sweep.found == {REASON_CODE_CHANGED: 1}, "the remainder raised — not «already»"
            [raised] = await _requests(graph)
            if raised.get("carry") == CARRY_CANDIDATE:
                break
            assert raised.get("carry") == CARRY_HOLDOUT
            # A holdout: this entry is set aside whole — its requests, position and journal.
            for label in ("ClaimReviewRequest", "KnowledgeClaim", "ClaimDelta"):
                await graph.query(f"MATCH (n:{label} {{entry_fqn: $e}}) DETACH DELETE n", e=entry)
        else:
            raise AssertionError("no candidate among thirty entries — the holdout share is wrong")

        carried, _ = await _carry_all(graph, changed=(N_PY,))

        assert carried.carried == 1
        claim = await _claim_of(graph, entry)
        assert (claim.check.commit, dict(claim.check.fingerprints)) == (
            "c2", {F: "fp-f-at-c1", QH: "fp-h", QG: f"fp-{QG}"},
        )
        assert (await _label_on_main(graph, entry)).kind == "verified_on_code"

    async def test_a_changed_file_of_a_symbol_the_verdict_read_is_the_model_s(self, graph: Neo4jRepository) -> None:
        entry, _ = await self._late(graph)

        report = await _complete(graph, "ai-council/m.py")

        assert (report.measured, report.still_pending) == (1, 1), "h measured; f and the quote stay unknown"
        claim = await _claim_of(graph, entry)
        assert dict(claim.check.fingerprints) == {F: "", QH: "fp-h"}
        await _sweep(graph)
        [raised] = await _requests(graph)
        assert (_short(raised), raised.get("carry")) == (("q", "main", (REASON_CODE_CHANGED,)), None), (
            "f — what the verdict read — is unknown: the model is asked"
        )

    async def test_an_unknown_symbol_the_line_never_measured_is_still_raised(self, graph: Neo4jRepository) -> None:
        """``h`` is there at c2 but unmeasured: glued to «unmeasured», the remainder reads as the code it
        was checked on, and nothing is ever raised about it."""
        entry, _ = await self._late(graph)
        await graph.query("MATCH (h:Function {fqn: $h}) REMOVE h.ast_fingerprint", h=f"{PID}::{QH}")

        report = await _complete(graph)

        assert (report.measured, report.still_pending) == (1, 1)
        await _sweep(graph)
        [raised] = await _requests(graph)
        assert _short(raised) == ("q", "main", (REASON_CODE_CHANGED,))

    async def test_a_decision_is_completed_without_a_request(self, graph: Neo4jRepository) -> None:
        entry, _ = await self._late(graph)
        await graph.query("MATCH (c:KnowledgeClaim {entry_fqn: $e}) SET c.kind = 'decision'", e=entry)

        report = await _complete(graph, N_PY)

        assert (report.measured, report.still_pending) == (1, 1)
        assert dict((await _claim_of(graph, entry)).check.fingerprints)[F] == "fp-f-at-c1"
        sweep = await _sweep(graph)
        assert (await _requests(graph), sweep.kind_exempt) == ([], 1), "KR-7 holds: no code task for a decision"

    async def test_a_position_a_review_holds_leased_is_not_listed(self, graph: Neo4jRepository) -> None:
        """That review answers on the line's code as it is; completing the position under it would make
        its answer read a position that moved, and refuse it."""
        entry, _ = await self._late(graph)
        held = await _standing(graph, entry, REASON_CODE_CHANGED)
        await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.status = 'leased'", f=held)

        assert await list_pending_checks(graph, project_id=PID) == ([], 0)

    async def test_a_line_that_moved_again_since_the_listing_is_stale(self, graph: Neo4jRepository) -> None:
        entry, _ = await self._late(graph)
        pending, _ = await list_pending_checks(graph, project_id=PID)
        await _main_at(graph, "c3", "2026-10-22T19:00:00+00:00")

        report = await complete_pending_checks(graph, project_id=PID, findings=[
            CheckFinding(p.claim_fqn, p.from_sha, p.to_sha) for p in pending
        ])

        assert (report.measured, report.stale) == (0, 1)
        assert dict((await _claim_of(graph, entry)).check.fingerprints) == {F: "", QH: ""}

    async def test_what_git_could_not_read_is_counted_and_said_on_the_panel(self, graph: Neo4jRepository) -> None:
        entry, _ = await self._late(graph)
        await _sweep(graph)  # the project's review state, as every pass leaves it
        pending, _ = await list_pending_checks(graph, project_id=PID)

        report = await complete_pending_checks(graph, project_id=PID, findings=[
            CheckFinding(p.claim_fqn, p.from_sha, p.to_sha, unreadable="c1 is not in the clone") for p in pending
        ])

        assert (report.unreadable, report.measured) == (1, 0)
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.checks_pending, health.checks_unreadable, health.checks_unreadable_why) == (
            1, 1, "c1 is not in the clone",
        )
        await _complete(graph)
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.checks_pending, health.checks_measured, health.checks_unreadable) == (0, 1, 0)

    async def test_the_pass_writes_the_number_the_live_count_would_say(self, graph: Neo4jRepository) -> None:
        """KR-37: after a pass the project's review state carries the number of its positions still naming
        code never compared — the live count it replaced, run here as an independent probe, says the same,
        a position a review holds leased (which the listing leaves out) included; and another project no
        pass counted carries no number, though the live count would have named it."""
        entry, _ = await self._late(graph)
        held = await _standing(graph, entry, REASON_CODE_CHANGED)
        await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.status = 'leased'", f=held)
        await _another_project_s_unknown_position(graph)
        assert await list_pending_checks(graph, project_id=PID) == ([], 0), "the leased position is not listed"

        await complete_pending_checks(graph, project_id=PID, findings=[])

        probe = {str(row["project_id"]): int(row["pending"]) for row in await graph.query(LIVE_COUNT_PROBE)}
        assert probe == {PID: 1, OTHER_PID: 1}, "the probe sees both projects' positions"
        [state] = await graph.query(
            "MATCH (s:KnowledgeReviewState {project_id: $pid}) RETURN s.checks_listed_at AS at", pid=PID,
        )
        healths = {h.project_id: h for h in await knowledge_review_health(graph)}
        assert (healths[PID].checks_pending, healths[PID].checks_pending_at) == (probe[PID], state["at"])
        assert OTHER_PID not in healths or healths[OTHER_PID].checks_pending is None, (
            "no pass counted the other project: not measured, not the live count"
        )

    async def test_the_health_read_reads_no_line_and_no_position(self, graph: Neo4jRepository) -> None:
        """KR-37: the health — /metrics once a minute, panel 07 — reads the projects' review states; no
        statement of it plans a scan of the branches or reads a position (the live count read 13 418
        branches and 10 800 positions of the stand for 11, 2026-11-09)."""
        await self._late(graph)
        await _complete(graph)
        await _another_project_s_unknown_position(graph)
        statements: list[tuple[str, dict[str, Any]]] = []
        real = graph.query

        async def recording(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
            statements.append((cypher, params))
            return await real(cypher, **params)

        with patch.object(graph, "query", recording):
            await knowledge_review_health(graph)

        assert statements, "the health read ran no statement"
        offending: dict[str, list[str]] = {}
        driver = graph._driver  # noqa: SLF001 — the plan, not the rows
        assert driver is not None
        async with driver.session(database="neo4j") as session:
            for cypher, params in statements:
                summary = await (await session.run(cast("LiteralString", f"EXPLAIN {cypher}"), params)).consume()
                operators = plan_operators(dict(summary.plan or {}))
                found = [
                    op for op in operators if ("NodeByLabelScan" in op and ":Branch" in op) or "KnowledgeClaim" in op
                ]
                if found:
                    offending[statement_name(cypher)] = found
        assert offending == {}, f"the health read reads lines or positions: {offending}"

    @pytest.mark.parametrize(("reasons", "asked_by_a_person", "edited", "closed"), [
        ((REASON_CODE_CHANGED,), False, False, True),
        ((REASON_CODE_CHANGED,), True, False, False),
        ((REASON_CODE_CHANGED, REASON_OLD_BASE), False, False, False),
        ((REASON_CODE_CHANGED,), False, True, False),
    ], ids=["code-moved-alone", "a-person-asked", "another-reason-too", "the-entry-edited-since"])
    async def test_a_code_task_raised_before_the_check_was_completed_is_closed_once_the_code_is_as_checked(  # noqa: PLR0913 — one case per row
        self, graph: Neo4jRepository, reasons: tuple[str, ...], asked_by_a_person: bool, edited: bool,
        closed: bool,
    ) -> None:
        """Raised while the check could not be completed (a pass git could not read, or a sweep before
        KR-14), the task asks whether the verdict holds on moved code. Completed, the check names the
        line's code exactly: nothing moved, and the model would be asked a question already answered.
        A person's request, a task with a reason of its own, and a verdict about an earlier text than
        the entry has now still stand."""
        entry, _ = await self._late(graph)
        standing = await _standing(graph, entry, *reasons)
        if asked_by_a_person:
            await graph.query(
                "MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.requested_at = $at, r.requested_by = 'u-1'",
                f=standing, at="2026-10-22T19:00:00+00:00",
            )

        assert (await _complete(graph)).still_pending == 0
        if edited:
            await graph.query("MATCH (k:KnowledgeEntry {fqn: $e}) SET k.content_hash = 'h2'", e=entry)
        sweep = await _sweep(graph)

        [request] = await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=standing)
        if closed:
            assert (request["r"]["status"], request["r"]["cause"], sweep.closed) == (
                "obsolete", CAUSE_CODE_AS_CHECKED, 1,
            ), "the code the task was raised for is the code the verdict was checked on"
            assert request["r"]["cause_at"] == request["r"]["obsoleted_at"], (
                "the program's summary probe counts closures by when their cause was written (KR-17)"
            )
        else:
            assert (request["r"]["status"], sweep.closed) == ("pending", 0)
        assert sweep.raised == 0, "nothing moved: no new state is raised either"


M_PY = "ai-council/m.py"
X = "python_function/x.x"
X_PY = "ai-council/x.py"


async def _confirm(repo: Neo4jRepository, *changed: str, unreadable: str = "") -> ConfirmReport:
    """The orchestrator's half, stood in: git says ``changed`` moved between each raise's two commits."""
    raises, standing = await list_unconfirmed_raises(repo, project_id=PID)
    assert standing == 0
    return await confirm_raises(repo, project_id=PID, findings=[
        RaiseFinding(r.request_fqn, r.from_sha, r.to_sha, changed_paths=tuple(changed), unreadable=unreadable)
        for r in raises
    ])


async def _request(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    [row] = await repo.query("MATCH (r:ClaimReviewRequest {fqn: $f}) RETURN properties(r) AS r", f=fqn)
    return dict(row["r"])


async def _phantom_raise(repo: Neo4jRepository, name: str = "a") -> tuple[str, str, str]:
    """A position checked on main at ``c1``; main moves to ``c2`` and the GRAPH says ``f`` moved with it
    — whether its file did is git's to say. The sweep raises the code task."""
    entry = await _entry(repo, name)
    await _main_at(repo, "c1", "2026-10-21T10:00:00+00:00")
    claim = await _position(repo, "main", entry)
    await _function(repo, PID, "fp-phantom")
    await _main_at(repo, "c2", "2026-10-22T11:00:00+00:00")
    await _sweep(repo)
    [raised] = await _requests(repo)
    return entry, claim, str(raised["fqn"])


@pytest.mark.requirement("R-KR-02", "R-KR-30")
class TestARaiseIsConfirmedByGit:
    """KR-17: git is the arbiter of a shift. A code task the sweep raised stands only when a file of the
    code it moved changed between the commit the verdict was checked on and the line's; otherwise it is
    closed in the same pass with its cause, and the model is not asked. Two lines on one commit cannot
    differ in code, and a borrowed position there raises nothing.

    WHAT TURNS THIS RED: no confirmation (the phantom stands for the model); a raise closed though its
    file changed; one closed though git could not say; a person's request closed; a raise with a reason
    of its own judged; a symbol the line lost refuted by files that cannot name it; the same-commit
    guard removed; the closure not counted where the panel reads it.
    """

    async def test_a_raise_is_listed_with_the_two_commits_git_is_asked_about(self, graph: Neo4jRepository) -> None:
        _, claim, fqn = await _phantom_raise(graph)

        [listed], standing = await list_unconfirmed_raises(graph, project_id=PID)

        assert (listed.request_fqn, listed.claim_fqn, listed.repo_id, listed.from_sha, listed.to_sha, standing) == (
            fqn, claim, REPO, "c1", "c2", 0,
        )

    async def test_a_shift_git_does_not_confirm_is_closed_in_the_same_pass(self, graph: Neo4jRepository) -> None:
        _, _, fqn = await _phantom_raise(graph)

        report = await _confirm(graph)

        assert (report.confirmed, report.unconfirmed, report.unreadable, report.stale, report.closed) == (0, 1, 0, 0, 1)
        request = await _request(graph, fqn)
        assert (request["status"], request["cause"], request["git_verdict"]) == (
            "obsolete", CAUSE_NO_FILE_CHANGED, UNCONFIRMED,
        )
        assert request["cause_at"] == request["obsoleted_at"] == request["git_judged_at"]
        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="run-x", limit=10, lease_for=timedelta(minutes=30),
            now=datetime.now(UTC) + CODE_QUIET + timedelta(days=1),
        )
        assert lease.items == [], "the model is not asked about a shift git did not see"
        assert await list_unconfirmed_raises(graph, project_id=PID) == ([], 0)

    async def test_control_a_shift_in_a_file_git_says_changed_stands_for_the_model(
        self, graph: Neo4jRepository,
    ) -> None:
        _, _, fqn = await _phantom_raise(graph)

        report = await _confirm(graph, M_PY)

        assert (report.confirmed, report.unconfirmed, report.closed) == (1, 0, 0)
        request = await _request(graph, fqn)
        assert (request["status"], request["git_verdict"], list(request["git_settled"])) == ("pending", CONFIRMED, [])
        assert await list_unconfirmed_raises(graph, project_id=PID) == ([], 0), "judged once"
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.raises_closed, health.raises_confirmed, health.raises_unconfirmed) == (0, 1, 0), (
            "the panel says what the last pass confirmed"
        )

    async def test_what_git_could_not_read_leaves_the_raise_and_is_asked_again(self, graph: Neo4jRepository) -> None:
        _, _, fqn = await _phantom_raise(graph)

        report = await _confirm(graph, unreadable="c1 is not in the clone")

        assert (report.unreadable, report.closed) == (1, 0)
        request = await _request(graph, fqn)
        assert (request["status"], request.get("git_verdict")) == ("pending", None)
        [again], _ = await list_unconfirmed_raises(graph, project_id=PID)
        assert again.request_fqn == fqn
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.raises_unreadable, health.raises_unreadable_why) == (1, "c1 is not in the clone")

    async def test_a_person_s_request_git_does_not_confirm_stands(self, graph: Neo4jRepository) -> None:
        _, _, fqn = await _phantom_raise(graph)
        await graph.query(
            "MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.requested_at = $at, r.requested_by = 'u-1'",
            f=fqn, at="2026-10-22T11:30:00+00:00",
        )

        report = await _confirm(graph)

        assert (report.unconfirmed, report.closed) == (1, 0)
        assert (await _request(graph, fqn))["status"] == "pending", "a person's request (R-KR-53) stands"

    async def test_a_raise_whose_code_returned_to_the_check_is_closed_as_checked_not_by_git(
        self, graph: Neo4jRepository,
    ) -> None:
        """Between the raise and git's answer the graph went back to the checked code (live, 2026-10-23
        16:01Z: nine such tasks): nothing differs, so the task closes — but git was asked about no file,
        and the cause says what happened, not that git found no change."""
        _, claim, fqn = await _phantom_raise(graph)
        [row] = await graph.query("MATCH (c:KnowledgeClaim {fqn: $c}) RETURN c.verified_fingerprints AS p", c=claim)
        await _function(graph, PID, json.loads(row["p"])[F])

        report = await _confirm(graph)

        assert (report.unconfirmed, report.closed) == (1, 1)
        request = await _request(graph, fqn)
        assert (request["status"], request["cause"], request["git_verdict"], list(request["git_settled"])) == (
            "obsolete", CAUSE_CODE_AS_CHECKED, UNCONFIRMED, [],
        )
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert health.raises_closed == 0, "the panel counts what git closed, and git closed nothing here"

    async def test_a_raise_a_run_takes_before_the_verdict_is_written_is_stale_not_judged(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A dispatcher run leases the task between git's verdict and its write: the run holds it, the
        verdict is not written, and the pass counts it as it stood — not as a raise git judged."""
        _, _, fqn = await _phantom_raise(graph)
        real = claim_confirming.project_roots

        async def a_run_takes_it_first(repo: Neo4jRepository, project_id: str) -> list[str]:
            await repo.query("MATCH (r:ClaimReviewRequest {fqn: $f}) SET r.status = 'leased'", f=fqn)
            return await real(repo, project_id)

        monkeypatch.setattr(claim_confirming, "project_roots", a_run_takes_it_first)

        report = await _confirm(graph)

        assert (report.confirmed, report.unconfirmed, report.stale, report.closed) == (0, 0, 1, 0)
        request = await _request(graph, fqn)
        assert (request["status"], request.get("git_verdict")) == ("leased", None)

    async def test_a_raise_with_a_reason_of_its_own_is_not_judged(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "b")
        await _position(graph, "main", entry)
        await _standing(graph, entry, REASON_CODE_CHANGED, REASON_CODE_CAUGHT_UP)

        assert await list_unconfirmed_raises(graph, project_id=PID) == ([], 0)

    async def test_a_symbol_the_line_lost_is_not_refuted_by_files_it_cannot_name(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "c")
        await _main_at(graph, "c1", "2026-10-21T10:00:00+00:00")
        await _position(graph, "main", entry)
        await graph.query("MATCH (f:Function {fqn: $f}) DETACH DELETE f", f=f"{PID}::{F}")
        await _main_at(graph, "c2", "2026-10-22T11:00:00+00:00")
        await _sweep(graph)
        [raised] = await _requests(graph)

        report = await _confirm(graph)

        assert (report.unreadable, report.closed) == (1, 0)
        assert (await _request(graph, str(raised["fqn"])))["status"] == "pending"

    async def _borrowed_world(self, graph: Neo4jRepository, feat_sha: str) -> SweepReport:
        """main's position checked at ``c1``; ``feat``'s overlay holds ``f`` with other bytes, at ``feat_sha``."""
        entry = await _entry(graph, "d")
        await _main_at(graph, "c1", "2026-10-21T10:00:00+00:00")
        await _position(graph, "main", entry)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            e=entry, f=f"{PID}::{F}",
        )
        await graph.upsert_node("File", f"{FEAT_OVERLAY}::file/ai-council/m.py", {
            "project_id": FEAT_OVERLAY, "path": "ai-council/m.py", "name": "m.py",
        })
        await _function(graph, FEAT_OVERLAY, "fp-feat")
        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha=feat_sha)
        return await _sweep(graph)

    async def test_two_lines_on_one_commit_raise_nothing_and_are_counted(self, graph: Neo4jRepository) -> None:
        report = await self._borrowed_world(graph, feat_sha="c1")

        assert (await _requests(graph), report.borrowed_same_commit) == ([], 1), (
            "two lines on one commit cannot differ in code: the difference is the graph's"
        )

    async def test_a_borrowed_shift_git_does_not_confirm_is_closed(self, graph: Neo4jRepository) -> None:
        report = await self._borrowed_world(graph, feat_sha="s1")
        [raised] = await _requests(graph)
        assert (_short(raised), report.borrowed_same_commit) == (("d", "feat", (REASON_BORROWED,)), 0)
        [listed], _ = await list_unconfirmed_raises(graph, project_id=PID)
        assert (listed.from_sha, listed.to_sha) == ("c1", "s1"), "the borrowed position's commit, the line's"

        confirmed = await _confirm(graph)

        assert confirmed.closed == 1
        assert (await _request(graph, str(raised["fqn"])))["cause"] == CAUSE_NO_FILE_CHANGED

    async def test_the_closures_reach_the_panel(self, graph: Neo4jRepository) -> None:
        await _phantom_raise(graph)
        await _confirm(graph)

        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]

        assert (health.raises_closed, health.raises_confirmed, health.raises_unconfirmed, health.raises_unreadable) == (
            1, 0, 1, 0,
        )


async def _read_three(repo: Neo4jRepository, entry: str) -> str:
    """A code verdict on main at ``c1`` that READ ``g`` over code holding ``f`` and ``g`` (``m.py``) and ``x``
    (``x.py``) — two files, so git can settle one and confirm the other."""
    await repo.upsert_node("File", f"{PID}::file/{X_PY}", {"project_id": PID, "path": X_PY, "name": "x.py"})
    await repo.upsert_node("Function", f"{PID}::{X}", {
        "project_id": PID, "name": "x", "file_path": X_PY, "ast_fingerprint": "fp-x",
    })
    await repo.upsert_node("Function", f"{PID}::{G}", {
        "project_id": PID, "name": "g", "file_path": M_PY, "ast_fingerprint": "fp-g",
    })
    await _main_at(repo, "c1", "2026-10-21T10:00:00+00:00")
    check = await code_check_on_line(
        repo, project_id=PID, repo_id=REPO, branch="main", commit="c1", text="`f`, `g` and `x` add one",
    )
    assert set(check.fingerprints) == {F, G, X}
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(
            kind="code_description", check=check, code_committed_at="2026-10-21T10:00:00+00:00",
            written_at="2026-10-20T00:00:00+00:00", checked_whole=True, checked_symbols=(G,),
            grounds=(Ground("code", "m.py", "def g(x):"),),
        ),
        provenance=Provenance(review_run="run-1", model="claude-x"), tier="agent",
    )])
    assert not outcome.refused, outcome.refused
    return outcome.applied[0].claim_fqn


@pytest.mark.requirement("R-KR-02")
class TestTheCarryReadsGitsAnswer:
    """KR-17: the carry reads the answer git gave the confirmation. A candidate git has not confirmed is
    not carried; a moved identity git settled is carried at its checked fingerprint, not at the graph's;
    a shift git settles entirely is refused.

    WHAT TURNS THIS RED: the carry listing unjudged candidates; the graph's word written for code git
    says did not change; an empty remainder carried as a move."""

    async def _candidate(self, graph: Neo4jRepository) -> tuple[str, str]:
        """``f`` moves in the graph only (``m.py`` unchanged), ``x`` really (``x.py`` changed) — both
        outside what the verdict read; one in ten names is a holdout and is skipped."""
        for i in range(30):
            entry = await _entry(graph, f"e{i}")
            claim = await _read_three(graph, entry)
            await _function(graph, PID, "fp-phantom")
            await graph.query("MATCH (x:Function {fqn: $x}) SET x.ast_fingerprint = 'fp-x2'", x=f"{PID}::{X}")
            await _main_at(graph, "c2", CARRY_AT)
            await _sweep(graph)
            offered = {r["entry_fqn"]: r for r in await _offered(graph)}
            if offered.get(entry, {}).get("carry") == CARRY_CANDIDATE:
                return entry, claim
            for label in ("ClaimReviewRequest", "KnowledgeClaim", "ClaimDelta"):
                await graph.query(f"MATCH (n:{label} {{entry_fqn: $e}}) DETACH DELETE n", e=entry)
            await _function(graph, PID, "fp-base")
            await graph.query("MATCH (x:Function {fqn: $x}) SET x.ast_fingerprint = 'fp-x'", x=f"{PID}::{X}")
        raise AssertionError("no candidate among thirty entries — the holdout share is wrong")

    async def test_a_candidate_git_has_not_judged_is_not_offered_to_the_carry(self, graph: Neo4jRepository) -> None:
        await self._candidate(graph)
        assert await list_carry_candidates(graph, project_id=PID) == ([], 0)

        await _confirm(graph, X_PY)

        [candidate], _ = await list_carry_candidates(graph, project_id=PID)
        assert candidate.sha == "c2"

    async def test_code_git_settled_is_carried_at_its_checked_fingerprint(self, graph: Neo4jRepository) -> None:
        entry, claim_fqn = await self._candidate(graph)

        report, _ = await _carry_all(graph, changed=(X_PY,))

        assert report.carried == 1
        claim = await _claim_of(graph, entry)
        assert (claim.fqn, claim.check.commit, dict(claim.check.fingerprints)) == (
            claim_fqn, "c2", {F: "fp-base", G: "fp-g", X: "fp-x2"},
        ), "m.py did not change: f keeps the fingerprint it was checked with, not the graph's phantom"

    async def test_a_shift_git_settles_entirely_is_not_carried(self, graph: Neo4jRepository) -> None:
        entry, _ = await self._candidate(graph)
        await _confirm(graph, X_PY)
        # x returns to its checked code in the graph; f still reads as moved, and git settled f.
        await graph.query("MATCH (x:Function {fqn: $x}) SET x.ast_fingerprint = 'fp-x'", x=f"{PID}::{X}")

        candidates, _ = await list_carry_candidates(graph, project_id=PID)
        report = await carry_claim_reviews(
            graph, project_id=PID, findings=[CarryFinding(c.request_fqn, True) for c in candidates],
        )

        assert (report.carried, report.refused) == (0, 1)
        [request] = await _offered(graph)
        assert (request["carry"], request["carry_refused"]) == (CARRY_REFUSED, "the graph moved what git did not")
        assert (await _claim_of(graph, entry)).check.commit == "c1"


#: The activity window graph-service ships (`settings.branch_overlay_active_days`) — the overlay refresh's.
WINDOW_DAYS = 30
FEAT_LINE = f"{PID}::branch/{REPO}/feat"


def _stored(moment: datetime) -> str:
    """An instant as the branch sweep stores a commit's time."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _feat_at(repo: Neo4jRepository, committed_at: datetime, *, demanded_at: str = "") -> None:
    """``feat``'s last commit — and an ask about the line, when ``demanded_at`` is given (KR-16)."""
    await repo.query(
        "MATCH (b:Branch {fqn: $b}) SET b.tip_committed_at = $at, b.overlay_demanded_at = $asked",
        b=FEAT_LINE, at=_stored(committed_at), asked=demanded_at or None,
    )


async def _live_positions(repo: Neo4jRepository, line: str) -> int:
    rows = await repo.query(
        "MATCH (c:KnowledgeClaim)-[:CLAIMED_ON]->(:Branch {fqn: $b}) WHERE coalesce(c.archived_at, '') = '' "
        "RETURN count(c) AS n", b=line,
    )
    return int(rows[0]["n"])


@pytest.mark.requirement("R-KR-04")
class TestALineNobodyWorksOnIsNotReviewed:
    """KR-16: a line whose last commit is older than the activity window, and that nobody asked about,
    gets no task — not about its own positions, not about the positions it reads — and a task standing on
    it is closed with its cause; its positions stay, they are the memory of what was checked. A commit
    inside the window, or an ask, brings it back, and what differs is raised then: states, not events.

    WHAT TURNS THIS RED: the line filter dropped (an idle line is swept as before); the window not read;
    a standing task left pending, or closed without its cause; a person's request closed; the base line
    judged by its age; the pair listing handing out an idle line's entries; the panel not told."""

    async def _moved_on_feat(self, graph: Neo4jRepository) -> str:
        entry = await _entry(graph, "a")
        await _position(graph, "feat", entry)
        await _function(graph, PID, "fp-new")
        return entry

    async def test_an_idle_line_raises_nothing_and_its_standing_task_is_closed_with_its_cause(
        self, graph: Neo4jRepository,
    ) -> None:
        now = datetime.now(UTC)
        await _feat_at(graph, now - timedelta(days=1))
        await self._moved_on_feat(graph)
        await _sweep(graph, active_days=WINDOW_DAYS)
        [raised] = await _requests(graph)
        assert _short(raised) == ("a", "feat", (REASON_CODE_CHANGED,)), "the control: a line worked on is reviewed"

        await _feat_at(graph, now - timedelta(days=60))
        report = await _sweep(graph, active_days=WINDOW_DAYS)

        assert await _requests(graph) == []
        [closed] = await _requests(graph, "obsolete")
        assert (closed["fqn"], closed["cause"], bool(closed.get("cause_at"))) == (
            raised["fqn"], CAUSE_LINE_INACTIVE.format(days=WINDOW_DAYS), True,
        )
        assert (report.lines, report.lines_inactive, report.closed_line_inactive, report.found) == (2, 1, 1, {})
        assert await _live_positions(graph, FEAT_LINE) == 1, "the position is the memory of what was checked"

    async def test_a_move_on_an_idle_line_is_raised_once_work_on_it_resumes(self, graph: Neo4jRepository) -> None:
        now = datetime.now(UTC)
        await _feat_at(graph, now - timedelta(days=60))
        await self._moved_on_feat(graph)
        idle = await _sweep(graph, active_days=WINDOW_DAYS)
        assert (idle.found, idle.lines_inactive, await _ever_raised(graph)) == ({}, 1, [])

        await _feat_at(graph, now - timedelta(hours=1))
        resumed = await _sweep(graph, active_days=WINDOW_DAYS)

        assert [_short(r) for r in await _requests(graph)] == [("a", "feat", (REASON_CODE_CHANGED,))]
        assert resumed.lines_inactive == 0

    async def test_a_line_somebody_asked_about_is_reviewed_whatever_its_age(self, graph: Neo4jRepository) -> None:
        await _feat_at(graph, datetime.now(UTC) - timedelta(days=60), demanded_at=_stored(datetime.now(UTC)))
        await self._moved_on_feat(graph)

        report = await _sweep(graph, active_days=WINDOW_DAYS)

        assert [_short(r) for r in await _requests(graph)] == [("a", "feat", (REASON_CODE_CHANGED,))]
        assert report.lines_inactive == 0

    async def test_the_base_line_is_reviewed_however_old_its_last_commit(self, graph: Neo4jRepository) -> None:
        """The control for the window: a quiet project's base is still the line everybody reads."""
        await _main_at(graph, "c1", _stored(datetime.now(UTC) - timedelta(days=90)))
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await _function(graph, PID, "fp-new")

        report = await _sweep(graph, active_days=WINDOW_DAYS)

        assert [_short(r) for r in await _requests(graph)] == [("a", "main", (REASON_CODE_CHANGED,))]
        assert report.lines_inactive == 0

    @pytest.mark.requirement("R-KR-53")
    async def test_a_person_s_request_on_an_idle_line_stands(self, graph: Neo4jRepository) -> None:
        """A person asking is the most direct evidence there is that somebody cares about the line."""
        now = datetime.now(UTC)
        await _feat_at(graph, now - timedelta(days=1))
        entry = await self._moved_on_feat(graph)
        await _sweep(graph, active_days=WINDOW_DAYS)
        await request_claim_reviews(graph, project_id=PID, entry_fqns=[entry], requested_by="someone")
        await _feat_at(graph, now - timedelta(days=60))

        report = await _sweep(graph, active_days=WINDOW_DAYS)

        [standing] = await _requests(graph)
        assert (standing["requested_by"], report.closed_line_inactive) == ("someone", 0)

    async def test_a_position_an_idle_line_reads_raises_nothing(self, graph: Neo4jRepository) -> None:
        """The line filter stands before detection 2, not inside it (KR-17's `borrowed_same_commit` is
        left as it is)."""
        now = datetime.now(UTC)
        entry = await _entry(graph, "a")
        await _position(graph, "main", entry)
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $e}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
            e=entry, f=f"{PID}::{F}",
        )
        await graph.upsert_node("File", f"{FEAT_OVERLAY}::file/ai-council/m.py", {
            "project_id": FEAT_OVERLAY, "path": "ai-council/m.py", "name": "m.py",
        })
        await _function(graph, FEAT_OVERLAY, "fp-feat")
        await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name="feat", sha="s1")
        await _feat_at(graph, now - timedelta(days=60))
        idle = await _sweep(graph, active_days=WINDOW_DAYS)
        assert (idle.found, await _ever_raised(graph)) == ({}, [])

        await _feat_at(graph, now - timedelta(days=1))
        await _sweep(graph, active_days=WINDOW_DAYS)

        assert [_short(r) for r in await _requests(graph)] == [("a", "feat", (REASON_BORROWED,))]

    async def test_the_pair_listing_hands_out_no_entry_of_an_idle_line(self, graph: Neo4jRepository) -> None:
        """The listing serves the lines the pass just called worked on: an entry written on an idle line
        is compared with its neighbours once work on the line resumes, and not lost meanwhile."""
        now = datetime.now(UTC)
        await _feat_at(graph, now - timedelta(days=60))
        await _sweep(graph, active_days=WINDOW_DAYS)  # the first comparing pass marks the old base compared
        entry = await _entry(graph, "new")
        await anchor_entry(graph, project_id=PID, entry_fqn=entry,
                           anchors=[BranchAnchor(repo_id=REPO, branch="feat", commit_sha="s1")])
        # Written after the first comparing pass and listed with no quiet window: an edit backdated
        # before that pass is the old base, marked compared silently (KR-23), and would list nothing.
        await _sweep(graph, active_days=WINDOW_DAYS)
        idle, _ = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))

        await _feat_at(graph, now - timedelta(days=1))
        await _sweep(graph, active_days=WINDOW_DAYS)
        resumed, _ = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))

        assert ([i.line_fqn for i in idle], [(i.entry_fqn, i.line_fqn) for i in resumed]) == (
            [], [(entry, FEAT_LINE)],
        )

    async def test_the_panel_reads_the_lines_served_and_the_tasks_closed(self, graph: Neo4jRepository) -> None:
        now = datetime.now(UTC)
        await _feat_at(graph, now - timedelta(days=1))
        await self._moved_on_feat(graph)
        await _sweep(graph, active_days=WINDOW_DAYS)
        await _feat_at(graph, now - timedelta(days=60))
        await _sweep(graph, active_days=WINDOW_DAYS)

        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]

        assert (health.lines_worked_on, health.lines_inactive, health.closed_line_inactive) == (1, 1, 1)


RELEASE = "release-1"
RELEASE_LINE = f"{PID}::branch/{REPO}/{RELEASE}"


async def _released(graph: Neo4jRepository, *, tip: str = "r1") -> str:
    """``release-1`` as the release build leaves it — or a branch pushed once with its author's work on it,
    which reads the same: cut from main with one commit, made yesterday, written by the branch writer
    itself, so its first recorded tip is that commit — and an entry reviewed there whose code then moved."""
    await upsert_branch(
        graph, project_id=PID, repo_id=REPO, name=RELEASE, tip_sha=tip,
        tip_committed_at=_stored(datetime.now(UTC) - timedelta(days=1)),
    )
    await set_branch_parent(graph, project_id=PID, repo_id=REPO, child=RELEASE, parent="main")
    entry = await _entry(graph, "a")
    await _position(graph, RELEASE, entry)
    await _function(graph, PID, "fp-new")
    return entry


@pytest.mark.requirement("R-KR-04")
class TestALineStillAtItsFirstTipIsNotReviewed:
    """KR-19: the birth of a line is not work on it. The release build cuts a release line from ``stable`` and
    makes exactly one commit there; that commit is the tip the branch writer records first, and while the
    line stays at it, nobody works on it — inside the activity window or not. An ask, or a move off it,
    brings the line in. Every line here is written by the branch writer itself (`upsert_branch`), never by a
    fixture holding the field: the writer recording the first tip is what these tests exercise.

    WHAT TURNS THIS RED: the writer not recording the first tip (the line reads as never recorded and is
    judged by its age — served); the rule not reading it; an ask not lifting an unmoved line; a move not
    bringing it back; the closure not naming its grounds."""

    async def _release(self, graph: Neo4jRepository, *, tip: str = "r1") -> str:
        return await _released(graph, tip=tip)

    async def test_a_line_still_at_the_tip_it_was_born_at_raises_nothing(self, graph: Neo4jRepository) -> None:
        await self._release(graph)

        report = await _sweep(graph, active_days=WINDOW_DAYS)

        assert (await _ever_raised(graph), report.lines, report.lines_inactive) == ([], 3, 1)
        assert await _live_positions(graph, RELEASE_LINE) == 1, "the position is the memory of what was checked"

    async def test_the_first_pass_after_the_writer_records_its_birth_closes_what_stands_there(
        self, graph: Neo4jRepository,
    ) -> None:
        """The rollout, as the stand lives it: a release line written before KR-19 has no first tip on
        record, so its age decides and it is served; the branch sweep writes it again and records the tip it
        is at; the next pass closes the task standing there, with the grounds."""
        await self._release(graph)
        await graph.query("MATCH (b:Branch {fqn: $b}) REMOVE b.tip_first_recorded", b=RELEASE_LINE)
        await _sweep(graph, active_days=WINDOW_DAYS)
        [raised] = await _requests(graph)
        assert _short(raised) == ("a", RELEASE, (REASON_CODE_CHANGED,)), (
            "the control: with no first tip on record, the line is judged by its age, as before KR-19"
        )

        await upsert_branch(graph, project_id=PID, repo_id=REPO, name=RELEASE, tip_sha="r1")
        report = await _sweep(graph, active_days=WINDOW_DAYS)

        assert await _requests(graph) == []
        [closed] = await _requests(graph, "obsolete")
        assert (closed["fqn"], closed["cause"], report.closed_line_inactive) == (
            raised["fqn"], CAUSE_LINE_INACTIVE.format(days=WINDOW_DAYS), 1,
        )

    async def test_a_line_somebody_asked_about_is_reviewed_at_the_tip_it_was_born_at(
        self, graph: Neo4jRepository,
    ) -> None:
        """A developer's first read on a branch nobody calls worked on orders its overlay — that order is
        the ask (`servicer._order_overlay_for_reader`)."""
        await self._release(graph)
        await graph.query(
            "MATCH (b:Branch {fqn: $b}) SET b.overlay_demanded_at = $at", b=RELEASE_LINE,
            at=_stored(datetime.now(UTC)),
        )

        report = await _sweep(graph, active_days=WINDOW_DAYS)

        assert ([_short(r) for r in await _requests(graph)], report.lines_inactive) == (
            [("a", RELEASE, (REASON_CODE_CHANGED,))], 0,
        )

    async def test_a_line_that_moved_off_its_first_tip_is_reviewed(self, graph: Neo4jRepository) -> None:
        """A hotfix on the release line: the work the rule exists to keep serving."""
        await self._release(graph)
        idle = await _sweep(graph, active_days=WINDOW_DAYS)
        assert (idle.lines_inactive, await _ever_raised(graph)) == (1, [])

        await upsert_branch(
            graph, project_id=PID, repo_id=REPO, name=RELEASE, tip_sha="hotfix",
            tip_committed_at=_stored(datetime.now(UTC) - timedelta(hours=1)),
        )
        moved = await _sweep(graph, active_days=WINDOW_DAYS)

        assert ([_short(r) for r in await _requests(graph)], moved.lines_inactive) == (
            [("a", RELEASE, (REASON_CODE_CHANGED,))], 0,
        )



async def _line(graph: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await graph.query("MATCH (b:Branch {fqn: $b}) RETURN properties(b) AS b", b=fqn)
    return dict(rows[0]["b"])


async def _read_on(graph: Neo4jRepository, line: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's Read of ``m.py`` on ``line`` through the hook's own road (`GetContextForPath`), and
    what that road leaves behind — the stamp and the order, written by a task the read does not wait
    for — waited for here. The repository roots come from state-service, which this test has not: none."""

    async def no_roots(*_: Any) -> tuple[str, ...]:  # noqa: ANN401
        return ()

    monkeypatch.setattr(repository_roots, "repo_roots", no_roots)
    servicer = GraphServiceImpl(repository=graph, audit=NullAuditEmitter())
    await servicer.get_context_for_path(ConventionsForPathRequest(
        project_id=PID, file_path="ai-council/m.py", branch=line, repo_id=REPO,
    ))
    await asyncio.gather(*list(servicer._reader_demand_tasks))  # noqa: SLF001 — the road's own task


async def _build(graph: Neo4jRepository, line: str, sha: str = "r1") -> None:
    """The branch-overlay pass building ``line``'s overlay under today's recipe — the real watermark write
    (`SET_OVERLAY_SHA`), which carries out the order and clears it."""
    await set_overlay_watermark(graph, project_id=PID, repo_id=REPO, name=line, sha=sha, recipe=OVERLAY_RECIPE)


@pytest.mark.requirement("R-KR-04")
class TestAReaderOnTheLineKeepsItServed:
    """KR-20, fact 2 end to end. A developer pushes ``feat/x`` once, with their work on it: the branch
    sweep first sees it at that commit, so the line is «born» there (KR-19) and nobody's work until it
    moves. They read on it through the hooks: the read orders the overlay, and the order lifted the line
    — until the overlay was built, because the build clears the order. The developer the review exists
    for was then left unserved on their own line until a second push. Now the read also stamps the reader
    (``reader_seen_at``), the build leaves the stamp, and the line stays served for the activity window.

    WHAT TURNS THIS RED: the rule reading only the order (the line goes idle once the overlay is built);
    the read path not stamping, or stamping only when the overlay lags; the build clearing the stamp."""

    async def test_a_line_read_on_stays_served_after_the_overlay_its_read_ordered_is_built(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _released(graph)
        await _read_on(graph, RELEASE, monkeypatch)
        read = await _line(graph, RELEASE_LINE)
        assert (bool(read.get("reader_seen_at")), bool(read.get("overlay_demanded_at"))) == (True, True), (
            "the read stamps the reader and orders the overlay it found never built"
        )
        served = await _sweep(graph, active_days=WINDOW_DAYS)
        [raised] = await _requests(graph)
        assert (_short(raised), served.lines_inactive) == (("a", RELEASE, (REASON_CODE_CHANGED,)), 0)

        await _build(graph, RELEASE)
        built = await _line(graph, RELEASE_LINE)
        assert (built.get("overlay_demanded_at"), built.get("reader_seen_at")) == (None, read["reader_seen_at"]), (
            "the build carries out the order and leaves the reader"
        )
        still = await _sweep(graph, active_days=WINDOW_DAYS)

        assert ([r["fqn"] for r in await _requests(graph)], await _requests(graph, "obsolete")) == ([raised["fqn"]], [])
        assert (still.lines_inactive, still.closed_line_inactive) == (0, 0)

    async def test_a_read_on_a_line_whose_overlay_is_current_serves_it_with_no_order(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The stamp is what differs from the order: a reader on a line whose overlay is built and current
        orders nothing, and is the reason the line is served."""
        await _released(graph)
        await _build(graph, RELEASE)
        idle = await _sweep(graph, active_days=WINDOW_DAYS)
        assert (idle.lines_inactive, await _ever_raised(graph)) == (1, []), "the control: nobody reads on it yet"

        await _read_on(graph, RELEASE, monkeypatch)
        read = await _line(graph, RELEASE_LINE)
        served = await _sweep(graph, active_days=WINDOW_DAYS)

        assert (bool(read.get("reader_seen_at")), read.get("overlay_demanded_at")) == (True, None)
        assert ([_short(r) for r in await _requests(graph)], served.lines_inactive) == (
            [("a", RELEASE, (REASON_CODE_CHANGED,))], 0,
        )

    async def test_an_order_with_no_reader_holds_the_line_only_until_the_build(self, graph: Neo4jRepository) -> None:
        """The control for the first test: the same line asked about by an ORDER alone (the review's own
        `DemandBranchOverlay`, ADR-146), never read on. The order lifts the line while it stands; the build
        carries it out, and the line — nobody reading on it, never moved — is nobody's work again: what
        stands there is closed, with every ground named."""
        await _released(graph)
        await graph.query(
            "MATCH (b:Branch {fqn: $b}) SET b.overlay_demanded_at = $at", b=RELEASE_LINE,
            at=_stored(datetime.now(UTC)),
        )
        await _sweep(graph, active_days=WINDOW_DAYS)
        [raised] = await _requests(graph)

        await _build(graph, RELEASE)
        idle = await _sweep(graph, active_days=WINDOW_DAYS)

        assert await _requests(graph) == []
        [closed] = await _requests(graph, "obsolete")
        assert (closed["fqn"], closed["cause"], idle.closed_line_inactive) == (
            raised["fqn"], CAUSE_LINE_INACTIVE.format(days=WINDOW_DAYS), 1,
        )
        assert "read on it" in closed["cause"], "the closure names the reader among its grounds"

    async def test_a_reader_older_than_the_window_does_not_hold_the_line(
        self, graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """One read does not hold a line for ever: the window ages the stamp as it ages a commit."""
        await _released(graph)
        await _read_on(graph, RELEASE, monkeypatch)
        await _sweep(graph, active_days=WINDOW_DAYS)
        await _build(graph, RELEASE)
        await graph.query(
            "MATCH (b:Branch {fqn: $b}) SET b.reader_seen_at = $at", b=RELEASE_LINE,
            at=_stored(datetime.now(UTC) - timedelta(days=WINDOW_DAYS + 1)),
        )

        idle = await _sweep(graph, active_days=WINDOW_DAYS)

        assert (await _requests(graph), idle.lines_inactive, idle.closed_line_inactive) == ([], 1, 1)
