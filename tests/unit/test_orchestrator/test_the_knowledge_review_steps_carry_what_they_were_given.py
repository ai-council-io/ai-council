"""The knowledge review's in-stack steps (ADR-195, KC-2.4, KC-2.19), each against a stand-in for its peer.

What it holds: the lease reaches the reviewer's task field for field — read off graph-service's own
message, so a field the queue learns to carry and this hop forgets is red here (a code task's commit,
a pair task's other entry); every outcome field
reaches the queue, the body's hash included; bodies are staged by name inside the run's directory,
an entry over the limit is never written and a deleted one is named; the reviewer's token is the
owner's, read-only, reading the reviewed line, never an admin's; the impediments journal gets the
runner's observations and the reviewer's own reports as separate rows; the dispatch is armed on the
configuration the product ships (R-KR-37).
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    DueClaimReviewProject,
    DueKnowledgeReviewCalibration,
    LeaseClaimReviewsResponse,
    LeasedClaimReview,
    LeasedClaimSymbol,
    ListDueClaimReviewsResponse,
    RecordClaimReviewOutcomesResponse,
)
from ai_council_proto.ai_council.review.v1 import KnowledgeReviewSettingsResponse
from ai_council_proto.ai_council.state.v1 import ReportAgentImpedimentResponse
from ai_council_shared.agent_budgets import KNOWLEDGE_REVIEW_ENTRIES_PER_RUN
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_JOB, KnowledgeReviewToolFailure
from ai_council_shared.auth import validate_jwt
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS
from ai_council_shared.staging import KNOWLEDGE_REVIEW_AREA
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from orchestrator_service.activities import knowledge_review as steps
from orchestrator_service.config import Settings, settings
from orchestrator_service.main import (
    KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID,
    ensure_knowledge_review_dispatch_schedule,
)
from orchestrator_service.workflows.knowledge_review import KnowledgeReviewRunWorkflow

pytestmark = pytest.mark.requirement("R-KR-11", "R-KR-12", "R-KR-37", "R-KR-40")

REPO = Path(__file__).resolve().parents[3]
PID = "11111111-2222-3333-4444-555555555555"
SECRET = "a-signing-secret-of-thirty-two-bytes-or-more!"


@dataclass
class _Project:
    id: str


@dataclass
class _Peers:
    """graph-service and state-service as the steps reach them; what each was asked."""

    bodies: dict[str, str] = field(default_factory=dict)
    #: Each entry's tags, as graph-service reads them with its body; an entry not named here has none.
    tags: dict[str, list[str]] = field(default_factory=dict)
    due: list[str] = field(default_factory=list)
    live: list[str] = field(default_factory=list)
    asked: list[tuple[str, Any]] = field(default_factory=list)
    #: Entries each project's reviewer was given today, as the due listing reports it.
    taken_today: dict[str, int] = field(default_factory=dict)
    #: Each project's due requests, as the due listing counts them; 1 for a project not named.
    due_counts: dict[str, int] = field(default_factory=dict)
    #: Of those, the ones a person asked for (R-KR-53).
    requested: dict[str, int] = field(default_factory=dict)
    #: Calibrations whose probes wait, by project.
    calibrations: list[str] = field(default_factory=list)
    #: Of a calibration's 3 due probes, how many a person asked for.
    calibration_requested: dict[str, int] = field(default_factory=dict)
    #: How each project is reviewed, as review-service answers — or its failure. A project not named
    #: here answers with what a project that set nothing gets.
    controls: dict[str, KnowledgeReviewSettingsResponse | Exception] = field(default_factory=dict)
    #: The account's hold, as the due listing reports it: until when, and why.
    held: tuple[str, str] = ("", "")

    # graph-service
    async def lease_claim_reviews(self, request: Any) -> LeaseClaimReviewsResponse:  # noqa: ANN401
        self.asked.append(("lease", request))
        return LEASE

    async def record_claim_review_outcomes(
        self, request: Any,  # noqa: ANN401
    ) -> RecordClaimReviewOutcomesResponse:
        self.asked.append(("record", request))
        return RecordClaimReviewOutcomesResponse(answered=1, closed=2, retried=3, failed=4,
                                                 waiting=5, lost=["p::lost"])

    async def list_due_claim_reviews(self, request: Any) -> ListDueClaimReviewsResponse:  # noqa: ANN401
        self.asked.append(("due", request))
        return ListDueClaimReviewsResponse(projects=[
            DueClaimReviewProject(
                project_id=pid, due=self.due_counts.get(pid, 1), oldest_raised_at="t",
                taken_today=self.taken_today.get(pid, 0), requested=self.requested.get(pid, 0),
            )
            for pid in self.due
        ], calibrations=[
            DueKnowledgeReviewCalibration(
                project_id=pid, calibration_fqn=f"{pid}::cal/1", due=3,
                requested=self.calibration_requested.get(pid, 0),
            )
            for pid in self.calibrations
        ], held_until=self.held[0], held_because=self.held[1])

    async def get_knowledge(self, request: Any) -> DomainJsonResponse:  # noqa: ANN401
        self.asked.append(("get", request))
        if request.fqn not in self.bodies:
            raise GRPCError(GRPCStatus.NOT_FOUND, "no such entry")
        body = self.bodies[request.fqn]
        return DomainJsonResponse(json_payload=json.dumps({
            "fqn": request.fqn, "content": body, "content_hash": f"hash-of-{len(body)}",
            "updated_at": "2026-09-30T10:00:00+00:00", "tags": self.tags.get(request.fqn, []),
        }))

    # review-service
    async def get_knowledge_review_settings(
        self, request: Any,  # noqa: ANN401
    ) -> KnowledgeReviewSettingsResponse:
        self.asked.append(("controls", request))
        answer = self.controls.get(request.project_id, KnowledgeReviewSettingsResponse(
            model="claude-sonnet-5", enabled=True,
        ))
        if isinstance(answer, Exception):
            raise answer
        return answer

    # state-service
    async def report_agent_impediment(self, request: Any) -> ReportAgentImpedimentResponse:  # noqa: ANN401
        self.asked.append(("impediment", request))
        return ReportAgentImpedimentResponse(id="r1")


@pytest.fixture
def peers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Peers:
    world = _Peers()

    def stub(cls: type, host: str, timeout: float | None = None) -> tuple[object, object]:
        _ = cls, host
        world.asked.append(("stub", timeout))
        return world, object()

    async def projects(state: object, *, include_deleting: bool) -> list[_Project]:
        _ = state
        assert include_deleting is False, "a project being deleted gets no run"
        return [_Project(pid) for pid in world.live]

    async def close(channel: object) -> None:
        _ = channel

    monkeypatch.setattr(steps, "create_stub", stub)
    monkeypatch.setattr(steps, "every_project", projects)
    monkeypatch.setattr(steps, "close_channel_safely", close)
    monkeypatch.setattr(settings, "clones_dir", str(tmp_path))
    monkeypatch.setattr(settings, "jwt_secret", SECRET)
    return world


SYMBOL = LeasedClaimSymbol(
    identity="python_function/m.f", name="f", kind="Function", file_path="m.py", start_line=3,
    end_line=9, fingerprint_now="fp2", fingerprint_checked="fp1", present=True,
)
ITEM = LeasedClaimReview(
    request_fqn="p::claim-review/1", task="code", entry_fqn="p::knowledge/note/x", entry_title="x",
    entry_type="decision", entry_hash="h1", current_hash="h2", content_chars=42,
    entry_written_at="2026-09-30T10:00:00+00:00", reasons=["code_changed"], raised_at="t0", attempts=1,
    from_commit="c1", symbols=[SYMBOL], affected_patterns=["m.py"], symbols_total=7,
)
PAIR_ITEM = LeasedClaimReview(
    request_fqn="p::claim-review/2", task="pair", entry_fqn="p::knowledge/note/y", entry_title="y",
    entry_type="note", entry_hash="h3", current_hash="h3", content_chars=17,
    entry_written_at="2026-10-01T05:00:00+00:00", reasons=["similar_entry"], raised_at="t0",
    other_entry_fqn="p::knowledge/note/x", other_entry_title="x", other_entry_type="decision",
    other_entry_hash="h2", other_content_chars=42, other_written_at="2026-09-30T10:00:00+00:00",
)
LEASE = LeaseClaimReviewsResponse(
    run_id="run-1", line_fqn="L-feat", repo_id="R", branch="feat", incarnation="2",
    checkout_sha="c9", lease_until="later", items=[ITEM, PAIR_ITEM], closed=3,
    checkout_committed_at="2026-09-29T17:00:36Z",
)


# --- the queue -------------------------------------------------------------------------------


async def test_every_field_of_the_lease_reaches_the_reviewer_s_item(peers: _Peers) -> None:
    lease = await steps.lease_knowledge_reviews(PID, "run-1", 4, 3600)

    [(_, request)] = [a for a in peers.asked if a[0] == "lease"]
    assert (request.project_id, request.run_id, request.limit, request.lease_seconds) == (
        PID, "run-1", 4, 3600,
    )
    assert (lease.line_fqn, lease.repo_id, lease.branch, lease.checkout_sha, lease.closed) == (
        "L-feat", "R", "feat", "c9", 3,
    )
    # Read off graph-service's message: every field it sends reaches the lease, but the line's
    # incarnation, which the run never reads.
    for name in {f.name for f in dataclasses.fields(LeaseClaimReviewsResponse)} - {
        "items", "incarnation",
    }:
        assert getattr(lease, name) == getattr(LEASE, name), name
    assert lease.checkout_committed_at == "2026-09-29T17:00:36Z"
    code, pair = lease.items
    # Read off graph-service's own message: a field it carries and the task drops is red here.
    told_elsewhere = {"raised_at", "attempts"}
    carried = {f.name for f in dataclasses.fields(LeasedClaimReview)} - told_elsewhere
    for item, sent in ((code, ITEM), (pair, PAIR_ITEM)):
        for name in carried - {"symbols"}:
            assert getattr(item, name) == getattr(sent, name) or list(getattr(item, name)) == list(
                getattr(sent, name),
            ), name
    assert (code.task, code.from_commit, pair.task, pair.other_entry_fqn) == (
        "code", "c1", "pair", "p::knowledge/note/x",
    )
    [symbol] = code.symbols
    for name in (f.name for f in dataclasses.fields(LeasedClaimSymbol)):
        assert getattr(symbol, name) == getattr(SYMBOL, name), name


async def test_the_lease_s_transport_outlives_its_budget(peers: _Peers) -> None:
    await steps.lease_knowledge_reviews(PID, "run-1", 4, 3600)

    timeouts = [t for kind, t in peers.asked if kind == "stub"]
    assert timeouts and timeouts[0] is not None
    assert timeouts[0] > steps.KNOWLEDGE_REVIEW_LEASE_BUDGET_S


async def test_every_outcome_field_reaches_the_queue(peers: _Peers) -> None:
    compared = steps.KnowledgeReviewComparison(
        first_by=["claude-sonnet-5"], second_by=["claude-opus-5-5"],
        first_actions=["duplicate knowledge/note/c"], second_actions=[], agreed=False,
    )
    sent = steps.KnowledgeReviewOutcomeRecord(
        request_fqn="p::claim-review/1", kind="answered", answer_json='{"a": 1}', cause="",
        model="m", answered_by=["m-real"], reviewed_hash="h-read", checked_sha="c9",
        checked_committed_at="2026-09-29T17:00:36Z", passes=3, confirmed_by=["claude-haiku-4-5"],
        comparison=compared, held_because=["the second opinion disagreed"], other_reviewed_hash="h-other",
        first_answered_by=["claude-sonnet-5-20260815"], prompt_identity="kr-1",
        resume_at="2026-10-20T11:00:00+00:00", failure_kind="instrument", failed_in="worker",
        worker_identity="w-code", diff_shown=True, tier="agent", evidence_kind="cut",
    )
    # A field left at its default reads the same on the wire whether the hop carried it or dropped
    # it: `resume_at`, `first_answered_by` and `prompt_identity` crossed unseen until 2026-10-13.
    defaults = steps.KnowledgeReviewOutcomeRecord()
    assert [n for n in vars(sent) if n != "cause" and getattr(sent, n) == getattr(defaults, n)] == []

    report = await steps.record_knowledge_review(PID, "run-1", [sent])

    [(_, request)] = [a for a in peers.asked if a[0] == "record"]
    [wire] = request.outcomes
    plain = {name: value for name, value in vars(sent).items() if name != "comparison"}
    assert {name: getattr(wire, name) for name in plain} == plain
    assert wire.comparison is not None
    assert {name: getattr(wire.comparison, name) for name in vars(compared)} == vars(compared)
    # And every field the wire declares is one the run fills.
    assert {f.name for f in dataclasses.fields(type(wire))} == set(vars(sent))
    assert (report.answered, report.closed, report.retried, report.failed, report.waiting,
            report.lost) == (1, 2, 3, 4, 5, ["p::lost"])


class _Runs:
    """Temporal's visibility as the listing reaches it: the runs it holds, or a failure."""

    def __init__(self, ids: list[str], *, fails: Exception | None = None) -> None:
        self.ids, self.fails, self.queries = ids, fails, []

    def list_workflows(self, query: str) -> Any:  # noqa: ANN401
        self.queries.append(query)

        async def _rows() -> Any:  # noqa: ANN401
            if self.fails is not None:
                raise self.fails
            for wf_id in self.ids:
                yield type("Row", (), {"id": wf_id})()

        return _rows()


async def test_the_dispatch_is_handed_live_projects_in_the_queue_s_order_and_the_runs_in_flight(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    peers.due = ["p-urgent", "p-gone", "p-mid", "p-late"]
    peers.live = ["p-late", "p-mid", "p-urgent"]
    runs = _Runs(["knowledge-review-p-mid-0"])
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: runs)
    monkeypatch.setattr(settings, "knowledge_review_runs_in_flight", 3)
    monkeypatch.setattr(settings, "knowledge_review_entries_per_run", 5)

    due = await steps.list_due_knowledge_reviews()

    assert [(w.project_id, w.due) for w in due.work] == [("p-urgent", 1), ("p-mid", 1), ("p-late", 1)]
    assert due.projects == ["p-urgent", "p-mid", "p-late"]
    assert (due.running, due.running_unknown, due.runs_in_flight) == (["knowledge-review-p-mid-0"], "", 3)
    assert (due.entries_per_run, due.held_back) == (5, [])
    # No dispatcher names the reviewer or its second opinion: each run reads the project's
    # setting (R-KR-38, KC-2.18).
    assert not hasattr(due, "model")
    [query] = runs.queries
    assert f"WorkflowType = '{KnowledgeReviewRunWorkflow.__name__}'" in query
    assert "ExecutionStatus = 'Running'" in query


@pytest.mark.requirement("R-KR-52", "R-KR-53")
async def test_a_project_that_cannot_take_anything_gets_no_run_and_is_named(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KC-2.18: switched off, budget spent, or settings unread — no slot is spent on a run that
    would take nothing, and the firing says which project and why."""
    peers.due = ["p-off", "p-spent", "p-left", "p-unread", "p-free"]
    peers.live = list(peers.due)
    peers.taken_today = {"p-spent": 40, "p-left": 39, "p-free": 900}
    peers.controls = {
        "p-off": KnowledgeReviewSettingsResponse(model="m", enabled=False),
        "p-spent": KnowledgeReviewSettingsResponse(model="m", enabled=True, daily_budget=40),
        "p-left": KnowledgeReviewSettingsResponse(model="m", enabled=True, daily_budget=40),
        "p-unread": GRPCError(GRPCStatus.UNAVAILABLE, "review-service is restarting"),
    }
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: _Runs([]))

    due = await steps.list_due_knowledge_reviews()

    assert due.projects == ["p-left", "p-free"]
    held = dict(line.split(": ", 1) for line in due.held_back)
    assert set(held) == {"p-off", "p-spent", "p-unread"}
    assert "switched off" in held["p-off"]
    assert "daily budget of 40" in held["p-spent"] and "00:00 UTC" in held["p-spent"]
    assert "review-service is restarting" in held["p-unread"]


@pytest.mark.requirement("R-KR-53")
async def test_a_spent_budget_still_runs_what_a_person_asked_for_and_only_that(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A review a person asked for is outside the budget: the project whose budget is spent gets a
    run sized to the asked-for requests alone — not to everything due, which its lease would refuse —
    and its calibration's probes, which the budget does hold, wait."""
    peers.due = ["p-asked", "p-spent", "p-asked-off", "p-asked-plain"]
    peers.live = list(peers.due)
    peers.taken_today = {"p-asked": 40, "p-spent": 40, "p-asked-off": 0, "p-asked-plain": 40}
    peers.due_counts = {"p-asked": 900, "p-spent": 900, "p-asked-off": 7, "p-asked-plain": 50}
    peers.requested = {"p-asked": 32, "p-asked-off": 7, "p-asked-plain": 1}
    peers.calibrations = ["p-asked"]
    budget = KnowledgeReviewSettingsResponse(model="m", enabled=True, daily_budget=40)
    peers.controls = {
        "p-asked": budget, "p-spent": budget, "p-asked-plain": budget,
        "p-asked-off": KnowledgeReviewSettingsResponse(model="m", enabled=False),
    }
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: _Runs([]))

    due = await steps.list_due_knowledge_reviews()

    assert [(w.project_id, w.due) for w in due.work] == [("p-asked", 32), ("p-asked-plain", 1)]
    assert due.calibrations == []
    held = dict(line.split(": ", 1) for line in due.held_back)
    # A project that runs is not named as held back — unless something of it (its calibration) is.
    assert set(held) == {"p-asked", "p-spent", "p-asked-off"}
    assert "calibration" in held["p-asked"] and "daily budget of 40" in held["p-asked"]
    assert "daily budget of 40" in held["p-spent"]
    assert "switched off" in held["p-asked-off"], "asking does not switch a paused review back on"


@pytest.mark.requirement("R-KR-53", "R-KR-20")
async def test_a_set_a_person_asked_for_runs_past_a_spent_budget_and_the_line_names_what_waits(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A measurement a person asked for (`request_calibration`) is work asked for, like the reviews
    of R-KR-53: its project's spent budget does not hold it, and the run is sized to the asked-for
    probes. What still waits is named — the live reviews nobody asked for, or the set nobody did."""
    peers.due = ["p-set", "p-both", "p-unasked-set"]
    peers.live = list(peers.due)
    peers.taken_today = dict.fromkeys(peers.due, 40)
    peers.requested = {"p-both": 5, "p-unasked-set": 5}
    peers.calibrations = ["p-set", "p-both", "p-unasked-set"]
    peers.calibration_requested = {"p-set": 2, "p-both": 3}
    budget = KnowledgeReviewSettingsResponse(model="m", enabled=True, daily_budget=40)
    peers.controls = dict.fromkeys(peers.due, budget)
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: _Runs([]))

    due = await steps.list_due_knowledge_reviews()

    assert [(c.project_id, c.due, c.requested) for c in due.calibrations] == [("p-set", 2, 2), ("p-both", 3, 3)]
    assert [(w.project_id, w.due) for w in due.work] == [("p-both", 5), ("p-unasked-set", 5)]
    held = dict(line.split(": ", 1) for line in due.held_back)
    assert set(held) == {"p-set", "p-unasked-set"}, "a project all of whose due work runs was named as held"
    assert held["p-set"].startswith("its live reviews wait") and "daily budget of 40" in held["p-set"]
    assert held["p-unasked-set"].startswith("its calibration waits")


@pytest.mark.requirement("R-KR-53")
async def test_a_budget_not_yet_spent_runs_everything_due(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    peers.due = ["p-asked"]
    peers.live = ["p-asked"]
    peers.taken_today = {"p-asked": 39}
    peers.due_counts = {"p-asked": 900}
    peers.requested = {"p-asked": 32}
    peers.calibrations = ["p-asked"]
    peers.controls = {"p-asked": KnowledgeReviewSettingsResponse(model="m", enabled=True, daily_budget=40)}
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: _Runs([]))

    due = await steps.list_due_knowledge_reviews()

    assert [(w.project_id, w.due) for w in due.work] == [("p-asked", 900)]
    assert [c.project_id for c in due.calibrations] == ["p-asked"]
    assert due.held_back == []


@pytest.mark.requirement("R-KR-52", "R-KR-20")
async def test_a_switched_off_project_s_calibration_gets_no_run_either(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    peers.live = ["p-off"]
    peers.controls = {"p-off": KnowledgeReviewSettingsResponse(model="m", enabled=False)}
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: _Runs([]))

    async def _due() -> ListDueClaimReviewsResponse:
        return ListDueClaimReviewsResponse(calibrations=[
            DueKnowledgeReviewCalibration(project_id="p-off", calibration_fqn="p-off::cal/1", due=3),
        ])

    monkeypatch.setattr(steps, "_due_projects", _due)

    due = await steps.list_due_knowledge_reviews()

    assert due.calibrations == []
    assert [line.split(": ", 1)[0] for line in due.held_back] == ["p-off"]


async def test_an_account_at_its_limit_starts_no_run_anywhere_and_says_until_when(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-10-13: the account met its limit and the dispatch went on starting four runs every two
    minutes, each refused in 0.6 s. Every project shares the account, so nothing is started — live
    work, asked-for work and calibrations alike — and the firing says why and until when."""
    peers.due = ["p-busy", "p-asked"]
    peers.live = list(peers.due)
    peers.requested = {"p-asked": 3}
    peers.calibrations = ["p-busy"]
    peers.held = ("2026-10-13T16:01:00+00:00", "the account is at its limit until 7pm")
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: _Runs(["knowledge-review-p-busy-0"]))

    due = await steps.list_due_knowledge_reviews()

    assert (due.work, due.projects, due.calibrations) == ([], [], [])
    assert due.held_until == "2026-10-13T16:01:00+00:00"
    assert due.held_back[0] == (
        "every project: the account is at its limit until 7pm — no review run starts before "
        "2026-10-13T16:01:00+00:00"
    )
    # What is in flight is still read: the firing reports it, and the cap still counts it.
    assert due.running == ["knowledge-review-p-busy-0"]


async def test_runs_in_flight_that_cannot_be_read_are_unknown_not_none(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    peers.due = ["p1"]
    peers.live = ["p1"]
    monkeypatch.setattr(
        steps, "_resolve_temporal_client", lambda: _Runs([], fails=RuntimeError("visibility is down")),
    )

    due = await steps.list_due_knowledge_reviews()

    assert due.running == []
    assert "visibility is down" in due.running_unknown


async def test_no_temporal_client_is_unknown_too(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    peers.due = ["p1"]
    peers.live = ["p1"]
    monkeypatch.setattr(steps, "_resolve_temporal_client", lambda: None)

    due = await steps.list_due_knowledge_reviews()

    assert "no Temporal client" in due.running_unknown


# --- the material ----------------------------------------------------------------------------


async def test_each_body_is_staged_by_name_inside_the_run_s_directory(
    peers: _Peers, tmp_path: Path,
) -> None:
    peers.bodies = {"e1": "first body", "e2": "x" * (ENTRY_MAX_CHARS + 1)}

    staged = await steps.stage_knowledge_review_bodies(PID, "run-1", ["e1", "e2", "gone"])

    run_dir = tmp_path / KNOWLEDGE_REVIEW_AREA / PID / "run-1"
    one, big, gone = staged.bodies
    assert (one.entry_fqn, one.body_ref, one.content_hash, one.chars, one.written_at) == (
        "e1", "0.md", "hash-of-10", 10, "2026-09-30T10:00:00+00:00",
    )
    assert (run_dir / "0.md").read_text() == "first body"
    # Over the limit: read, measured, never written — the run closes it by its size.
    assert (big.body_ref, big.chars, big.unreadable) == ("", ENTRY_MAX_CHARS + 1, "")
    assert not (run_dir / "1.md").exists()
    assert gone.unreadable and "no longer in the knowledge base" in gone.unreadable
    assert sorted(p.name for p in run_dir.iterdir()) == ["0.md"]


async def test_a_program_entry_is_staged_with_its_status(peers: _Peers) -> None:
    """A program's entry carries its status in a tag, not in its title (ADR-236, decision 1): the staging reads it
    off the entry it reads, so the reviewer can be told it (decision 13, RM-2.3). An entry of no program has none."""
    peers.bodies = {"item": "make f add two", "note": "f adds one"}
    peers.tags = {"item": ["rm-program", "rm-item", "status-in-progress"], "note": ["status-open", "arch"]}

    item, note = (await steps.stage_knowledge_review_bodies(PID, "run-1", ["item", "note"])).bodies

    assert (item.program_status, note.program_status) == ("in-progress", "")


async def test_each_body_is_read_as_the_lease_s_line_reads_it(peers: _Peers) -> None:
    """A position is an entry's position on one line, and an entry has a text per line (ADR-233, BR-4.4d): the body
    the reviewer reads is the one a reader standing on the lease's line gets — the hash the verdict is judged
    against there — not the default line's."""
    peers.bodies = {"e1": "first body"}

    await steps.stage_knowledge_review_bodies(PID, "run-1", ["e1"], None, "", repo_id="repo-1", branch="feat/x")

    [(_, request)] = [asked for asked in peers.asked if asked[0] == "get"]
    assert (request.fqn, request.repo_id, request.branch) == ("e1", "repo-1", "feat/x")


@pytest.mark.requirement("R-KR-07")
async def test_a_long_entry_is_staged_whole_down_to_an_amendment_far_below(
    peers: _Peers, tmp_path: Path,
) -> None:
    """KC-3.1: an old-base entry that withdraws its opening far below is staged whole — the reviewer
    reads the amendment, not only the opening it cancels."""
    body = "`f` adds one.\n" + "context. " * 15_000 + "\nAMENDMENT: the opening is withdrawn.\n"
    peers.bodies = {"e1": body}

    [staged] = (await steps.stage_knowledge_review_bodies(PID, "run-1", ["e1"])).bodies

    assert (tmp_path / KNOWLEDGE_REVIEW_AREA / PID / "run-1" / staged.body_ref).read_text() == body


async def test_a_run_address_that_escapes_the_area_stages_nothing(peers: _Peers) -> None:
    with pytest.raises(ValueError, match="outside"):
        await steps.stage_knowledge_review_bodies(PID, "../../etc", ["e1"])

    assert not [a for a in peers.asked if a[0] == "get"]


async def test_the_run_s_bodies_are_dropped_and_nothing_beside_them(
    peers: _Peers, tmp_path: Path,
) -> None:
    peers.bodies = {"e1": "body"}
    await steps.stage_knowledge_review_bodies(PID, "run-1", ["e1"])
    await steps.stage_knowledge_review_bodies(PID, "run-2", ["e1"])

    await steps.drop_knowledge_review_material(PID, "run-1")

    area = tmp_path / KNOWLEDGE_REVIEW_AREA / PID
    assert sorted(p.name for p in area.iterdir()) == ["run-2"]


# --- the reviewer's token --------------------------------------------------------------------


@pytest.mark.requirement("R-KR-40")
async def test_the_reviewer_s_token_reads_its_line_and_nothing_else(peers: _Peers) -> None:
    token = await steps.mint_knowledge_review_token("owner-1", "co-1", "feat", 600)

    info = validate_jwt(token, SECRET)
    assert (info.user_id, info.company_id, info.role) == ("owner-1", "co-1", "user")
    assert (info.read_only, info.reads_branch, info.job) == (True, "feat", KNOWLEDGE_REVIEW_JOB)
    assert peers.asked == []


async def test_no_owner_or_no_secret_mints_nothing(
    peers: _Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await steps.mint_knowledge_review_token("", "co-1", "feat", 600) == ""
    monkeypatch.setattr(settings, "jwt_secret", "")
    assert await steps.mint_knowledge_review_token("owner-1", "co-1", "feat", 600) == ""
    assert peers.asked == []


# --- the journal -----------------------------------------------------------------------------


@pytest.mark.requirement("R-KR-12")
async def test_the_runner_s_observations_and_the_reviewer_s_reports_are_separate_rows(
    peers: _Peers,
) -> None:
    written = await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id="run-1", branch="feat", entry_titles=["x", "y"],
        failures=[
            KnowledgeReviewToolFailure(tool="mcp__ai-council__search_code", query="q" * 500,
                                       why="Error: 500", observed=True),
            KnowledgeReviewToolFailure(tool="grep_code", query="lru_cache",
                                       why="empty; Grep found it"),
        ],
        refused_tools=["Bash", "Bash"],
    ))

    rows = [request for kind, request in peers.asked if kind == "impediment"]
    assert written == len(rows) == 2
    seen, said = rows
    assert "runner" in seen.reported_by and "runner" not in said.reported_by
    assert all(KNOWLEDGE_REVIEW_JOB in r.reported_by and r.project_id == PID for r in rows)
    assert "mcp__ai-council__search_code(" in seen.could_not and "Error: 500" in seen.could_not
    assert "q" * 500 not in seen.could_not, "a query is quoted, not transcribed"
    assert "refused: Bash" in seen.could_not
    assert said.could_not == "grep_code(lru_cache): empty; Grep found it"
    assert "feat" in seen.subject and "run-1" in seen.subject and "x; y" in seen.subject


async def test_a_subject_names_every_entry_within_the_journal_s_column(peers: _Peers) -> None:
    """The journal's subject column holds 512 characters; four entry titles of this base do not fit
    whole (measured 2026-10-01: the write failed with the database's own error and the reviewer's
    failed searches never reached System Health). Each title keeps its beginning instead."""
    titles = [f"{word} " + "a long knowledge entry title " * 12 for word in ("first", "second", "third", "fourth")]

    await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id="01a0f773-3f8b-7715-988c-a647e3e539ac", branch="main",
        entry_titles=titles,
        failures=[KnowledgeReviewToolFailure(tool="grep_code", query="q", why="empty")],
    ))

    [row] = [request for kind, request in peers.asked if kind == "impediment"]
    assert len(row.subject) <= steps.IMPEDIMENT_SUBJECT_MAX_CHARS
    for title in titles:
        assert title[:40] in row.subject, title[:40]


async def test_titles_that_fit_whole_are_not_cut(peers: _Peers) -> None:
    long_title = "a long entry title " * 15
    titles = [long_title, "short one", "short two", "short three"]

    await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id="01a0f773-3f8b-7715-988c-a647e3e539ac", branch="main",
        entry_titles=titles,
        failures=[KnowledgeReviewToolFailure(tool="grep_code", query="q", why="empty")],
    ))

    [row] = [request for kind, request in peers.asked if kind == "impediment"]
    assert row.subject.endswith("; ".join(titles))


async def test_titles_that_fill_the_column_exactly_are_not_cut(peers: _Peers) -> None:
    run_id = "01a0f773-3f8b-7715-988c-a647e3e539ac"
    head = f"knowledge review of 2 entries on main (run {run_id}): "
    room = steps.IMPEDIMENT_SUBJECT_MAX_CHARS - len(head) - len("; ")
    titles = ["a" * (room // 2), "b" * (room - room // 2)]

    await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id=run_id, branch="main", entry_titles=titles,
        failures=[KnowledgeReviewToolFailure(tool="grep_code", query="q", why="empty")],
    ))

    [row] = [request for kind, request in peers.asked if kind == "impediment"]
    assert row.subject == head + "; ".join(titles)
    assert len(row.subject) == steps.IMPEDIMENT_SUBJECT_MAX_CHARS


async def test_short_titles_stay_whole_and_the_long_one_takes_what_is_left(peers: _Peers) -> None:
    long_title = "a long entry title " * 40
    short = ["short one", "short two", "short three"]

    await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id="01a0f773-3f8b-7715-988c-a647e3e539ac", branch="main",
        entry_titles=[long_title, *short],
        failures=[KnowledgeReviewToolFailure(tool="grep_code", query="q", why="empty")],
    ))

    [row] = [request for kind, request in peers.asked if kind == "impediment"]
    assert len(row.subject) == steps.IMPEDIMENT_SUBJECT_MAX_CHARS
    assert row.subject.endswith("…; " + "; ".join(short))
    assert long_title[:300] in row.subject


@pytest.mark.parametrize(("branch", "count"), [
    # Ten times the entries a run takes by default (KNOWLEDGE_REVIEW_ENTRIES_PER_RUN).
    ("main", 10 * KNOWLEDGE_REVIEW_ENTRIES_PER_RUN),
    # A branch name longer than the column leaves no room for any title.
    ("feature/" + "x" * 600, 1),
])
async def test_a_subject_that_cannot_fit_whole_ends_with_the_mark_that_says_so(
    peers: _Peers, branch: str, count: int,
) -> None:
    await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id="run-1", branch=branch,
        entry_titles=[f"entry {i} " + "title " * 30 for i in range(count)],
        failures=[KnowledgeReviewToolFailure(tool="grep_code", query="q", why="empty")],
    ))

    [row] = [request for kind, request in peers.asked if kind == "impediment"]
    assert len(row.subject) <= steps.IMPEDIMENT_SUBJECT_MAX_CHARS
    assert row.subject.endswith("…")


def test_the_subject_s_bound_is_the_journal_s_column() -> None:
    from state_service.models import AgentImpedimentReport

    column = AgentImpedimentReport.__table__.c.subject.type
    assert getattr(column, "length", None) == steps.IMPEDIMENT_SUBJECT_MAX_CHARS


async def test_a_run_whose_tools_all_worked_writes_no_row(peers: _Peers) -> None:
    written = await steps.report_knowledge_review_impediments(steps.KnowledgeReviewImpediments(
        project_id=PID, run_id="run-1", branch="feat",
    ))

    assert written == 0
    assert not [a for a in peers.asked if a[0] == "impediment"]


# --- the schedule ----------------------------------------------------------------------------

_SWITCH = "AI_COUNCIL_KNOWLEDGE_REVIEW_DISPATCH_ENABLED"


@pytest.mark.requirement("R-KR-37")
class TestTheDispatchIsArmedOnTheShippedConfiguration:
    def test_the_setting_defaults_on(self) -> None:
        assert Settings.model_fields["knowledge_review_dispatch_enabled"].default is True

    def test_compose_does_not_switch_it_off(self) -> None:
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        defaults = re.findall(rf"{_SWITCH}:\s*\$\{{{_SWITCH}:-(\w+)\}}", compose)
        assert defaults == ["true"], defaults

    @pytest.mark.requirement("R-KR-38")
    def test_no_model_of_a_project_s_review_is_named_in_the_environment(self) -> None:
        """KC-2.18: the second opinion was the installation's environment variable, hidden from
        every project; it is the project's setting now, and nothing in the shipped configuration
        names a model the review spends."""
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        example = (REPO / "infrastructure" / ".env.example").read_text()
        assert "KNOWLEDGE_REVIEW_CONFIRM_MODELS" not in compose + example
        assert not [name for name in Settings.model_fields if "model" in name and "knowledge_review" in name]

    def test_every_setting_reaches_the_orchestrator_and_is_documented(self) -> None:
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        example = (REPO / "infrastructure" / ".env.example").read_text()
        for name in Settings.model_fields:
            if name.startswith("knowledge_review_"):
                variable = f"AI_COUNCIL_{name.upper()}"
                assert f"{variable}: ${{{variable}:-" in compose, variable
                assert variable in example, variable


class _FakeHandle:
    def __init__(self, client: _FakeClient, schedule_id: str) -> None:
        self._client, self._id = client, schedule_id

    async def delete(self) -> None:
        self._client.deleted.append(self._id)


class _FakeClient:
    def __init__(self) -> None:
        self.created: list[tuple[str, object]] = []
        self.deleted: list[str] = []

    async def create_schedule(self, schedule_id: str, schedule: object) -> None:
        self.created.append((schedule_id, schedule))

    def get_schedule_handle(self, schedule_id: str) -> _FakeHandle:
        return _FakeHandle(self, schedule_id)


async def test_switching_it_off_removes_the_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "knowledge_review_dispatch_enabled", False)
    client = _FakeClient()

    await ensure_knowledge_review_dispatch_schedule(client)  # type: ignore[arg-type]

    assert (client.created, client.deleted) == ([], [KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID])


async def test_switched_on_it_fires_the_dispatch_at_the_configured_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "knowledge_review_dispatch_enabled", True)
    monkeypatch.setattr(settings, "knowledge_review_dispatch_interval_seconds", 1234)
    client = _FakeClient()

    await ensure_knowledge_review_dispatch_schedule(client)  # type: ignore[arg-type]

    assert [sid for sid, _ in client.created] == [KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID]
    schedule = client.created[0][1]
    assert schedule.action.workflow == "KnowledgeReviewDispatchWorkflow"  # type: ignore[attr-defined]
    [interval] = schedule.spec.intervals  # type: ignore[attr-defined]
    assert interval.every.total_seconds() == 1234  # noqa: PLR2004


@pytest.mark.requirement("R-KR-38")
async def test_the_reviewer_is_whatever_review_service_reads_from_the_project_s_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_proto.ai_council.review.v1 import KnowledgeReviewSettingsResponse
    from orchestrator_service.activities import knowledge_review

    asked: list[str] = []

    class _Review:
        async def get_knowledge_review_settings(self, request: Any) -> KnowledgeReviewSettingsResponse:  # noqa: ANN401
            asked.append(request.project_id)
            return KnowledgeReviewSettingsResponse(
                model="claude-opus-5-5", unusable_reason="the stored model is not offered",
            )

    async def close(channel: object) -> None:
        del channel

    monkeypatch.setattr(knowledge_review, "create_stub", lambda cls, host, **_: (_Review(), object()))
    monkeypatch.setattr(knowledge_review, "close_channel_safely", close)

    reviewer = await knowledge_review.knowledge_reviewer_of(PID)

    assert asked == [PID]
    assert (reviewer.model, reviewer.unusable) == ("claude-opus-5-5", "the stored model is not offered")

