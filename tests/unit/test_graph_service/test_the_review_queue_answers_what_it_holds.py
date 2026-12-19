"""`LeaseClaimReviews`, `RecordClaimReviewOutcomes` and `ListDueClaimReviews` (ADR-195, KC-2.4,
KC-2.19): the queue's answer reaches the caller field for field, and the caller's outcomes reach the
queue field for field.

Every field is read off the producer's dataclasses — `Lease`, `LeasedReview`, `LeasedSymbol`,
`ReviewOutcome`, `RecordReport`, `DueProject`, `ReviewQueue`, `RequestedReviews` — so a field the
domain learns to carry and the RPC forgets fails here, not in a reviewer's task that silently lacks
it: a code task's commit and changed symbols, a pair task's other entry, the run's word that a
verdict waits for a person, the count of reviews a person asked for outside the budget.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ClaimReviewComparison,
    ClaimReviewOutcome,
    GetKnowledgeReviewQueueRequest,
    LeaseClaimReviewsRequest,
    ListDueClaimReviewsRequest,
    RecordClaimReviewOutcomesRequest,
    RequestClaimReviewsRequest,
)
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain import claim_review_calibration as calibration
from graph_service.domain import claim_review_queue as queue
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

pytestmark = [pytest.mark.asyncio, pytest.mark.requirement("R-KR-11")]

SYMBOL = queue.LeasedSymbol(
    identity="python_function/a.f", name="f", kind="Function", file_path="a.py",
    start_line=3, end_line=9, fingerprint_now="fp2", fingerprint_checked="fp1", present=True,
)
UNPLACED = dataclasses.replace(SYMBOL, identity="file/a.py", start_line=None, end_line=None)
CODE = queue.LeasedReview(
    request_fqn="p::claim-review/1", task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn="p::knowledge/note/x",
    entry_title="x", entry_type="decision", entry_hash="h1", current_hash="h2", content_chars=42,
    entry_written_at="2026-09-30T10:00:00+00:00", reasons=("code_changed",),
    raised_at="2026-10-01T06:00:00+00:00", attempts=1, affected_patterns=("a.py",),
    from_commit="c1", symbols=(SYMBOL, UNPLACED), symbols_total=7,
)
PAIR = queue.LeasedReview(
    request_fqn="p::claim-review/2", task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn="p::knowledge/note/y",
    entry_title="y", entry_type="note", entry_hash="h3", current_hash="h3", content_chars=17,
    entry_written_at="2026-10-01T05:00:00+00:00", reasons=("similar_entry",),
    raised_at="2026-10-01T06:00:00+00:00", attempts=0, affected_patterns=(),
    other_entry_fqn="p::knowledge/note/x", other_entry_title="x", other_entry_type="decision",
    other_entry_hash="h2", other_content_chars=42, other_written_at="2026-09-30T10:00:00+00:00",
)
LEASE = queue.Lease(
    run_id="run-1", line_fqn="L", repo_id="R", branch="feat", incarnation="2",
    checkout_sha="c9", lease_until="2026-10-01T07:00:00+00:00",
    items=[CODE, PAIR], closed=3, checkout_committed_at="2026-09-29T17:00:36Z",
)
REPORT = queue.RecordReport(answered=1, closed=2, retried=3, failed=4, waiting=5, lost=("p::x",))


@pytest.fixture
def leased(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def lease(repo: object, **kwargs: Any) -> queue.Lease:  # noqa: ANN401
        calls.append(kwargs)
        return LEASE

    monkeypatch.setattr(queue, "lease_claim_reviews", lease)
    return calls


def _same(produced: object, carried: object, path: str) -> None:
    """Every field of a producer's dataclass is on the message, with its value."""
    for field in dataclasses.fields(produced):  # type: ignore[arg-type]
        value, wire = getattr(produced, field.name), getattr(carried, field.name)
        where = f"{path}.{field.name}"
        if dataclasses.is_dataclass(value):
            _same(value, wire, where)
        elif isinstance(value, (list, tuple)) and value and dataclasses.is_dataclass(value[0]):
            assert len(wire) == len(value), where
            for i, (one, other) in enumerate(zip(value, wire, strict=True)):
                _same(one, other, f"{where}[{i}]")
        elif value is None:
            assert wire in (None, 0), f"{where}: absence is carried as absence, got {wire!r}"
        elif isinstance(value, tuple):
            assert list(wire) == list(value), where
        else:
            assert wire == value, where


async def test_every_field_of_a_lease_reaches_the_caller(leased: list[dict[str, Any]]) -> None:
    response = await GraphServiceImpl(repository=object()).lease_claim_reviews(  # type: ignore[arg-type]
        LeaseClaimReviewsRequest(project_id="p", run_id="run-1", limit=4, lease_seconds=1800),
    )

    _same(LEASE, response, "lease")
    assert leased == [{
        "project_id": "p", "run_id": "run-1", "limit": 4, "lease_for": timedelta(seconds=1800),
        "material_budget_chars": queue.DEFAULT_MATERIAL_BUDGET_CHARS, "probes": False,
        "daily_budget": None,
    }]


async def test_a_calibration_run_leases_probes(leased: list[dict[str, Any]]) -> None:
    await GraphServiceImpl(repository=object()).lease_claim_reviews(  # type: ignore[arg-type]
        LeaseClaimReviewsRequest(project_id="p", run_id="run-1", limit=4, lease_seconds=1800, probes=True),
    )

    assert [call["probes"] for call in leased] == [True]


async def test_each_task_carries_its_own_evidence(leased: list[dict[str, Any]]) -> None:  # noqa: ARG001
    """A code task names the commit its diff runs from; a pair task names its other entry."""
    response = await GraphServiceImpl(repository=object()).lease_claim_reviews(  # type: ignore[arg-type]
        LeaseClaimReviewsRequest(project_id="p", run_id="run-1", limit=4, lease_seconds=1800),
    )

    code, pair = response.items
    assert (code.task, code.from_commit, code.other_entry_fqn) == (KNOWLEDGE_REVIEW_TASK_CODE, "c1", "")
    assert (pair.task, pair.from_commit, pair.other_entry_fqn) == (
        KNOWLEDGE_REVIEW_TASK_PAIR, "", "p::knowledge/note/x",
    )


async def test_the_caller_may_name_the_material_budget(leased: list[dict[str, Any]]) -> None:
    await GraphServiceImpl(repository=object()).lease_claim_reviews(  # type: ignore[arg-type]
        LeaseClaimReviewsRequest(
            project_id="p", run_id="r", limit=1, lease_seconds=60, material_budget_chars=500,
        ),
    )

    assert leased[0]["material_budget_chars"] == 500


@pytest.mark.parametrize("request_", [
    LeaseClaimReviewsRequest(run_id="r", limit=1, lease_seconds=60),
    LeaseClaimReviewsRequest(project_id="p", limit=1, lease_seconds=60),
    LeaseClaimReviewsRequest(project_id="p", run_id="r", limit=0, lease_seconds=60),
    LeaseClaimReviewsRequest(project_id="p", run_id="r", limit=1, lease_seconds=0),
    LeaseClaimReviewsRequest(project_id="p", run_id="r", limit=1, lease_seconds=60,
                             material_budget_chars=-1),
], ids=["no-project", "no-run", "no-room", "no-lease", "negative-budget"])
async def test_a_malformed_lease_is_refused(
    leased: list[dict[str, Any]], request_: LeaseClaimReviewsRequest,
) -> None:
    with pytest.raises(GRPCError) as refused:
        await GraphServiceImpl(repository=object()).lease_claim_reviews(request_)  # type: ignore[arg-type]

    assert refused.value.status == GRPCStatus.INVALID_ARGUMENT
    assert leased == []


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def record(repo: object, **kwargs: Any) -> queue.RecordReport:  # noqa: ANN401
        calls.append(kwargs)
        return REPORT

    monkeypatch.setattr(queue, "record_claim_review_outcomes", record)
    return calls


async def test_every_outcome_reaches_the_queue_and_every_count_comes_back(
    recorded: list[dict[str, Any]],
) -> None:
    compared = queue.ReviewComparison(
        first_by=("claude-sonnet-5",), second_by=("claude-opus-5-5",),
        first_actions=("duplicate knowledge/note/c",), second_actions=(), agreed=False,
    )
    sent = queue.ReviewOutcome(
        request_fqn="p::claim-review/1", kind=queue.OUTCOME_ANSWERED, answer_json='{"a": 1}',
        cause="", model="m", answered_by=("m-real",), reviewed_hash="h-read", checked_sha="c9",
        checked_committed_at="2026-09-29T17:00:36Z", passes=3, confirmed_by=("claude-haiku-4-5",),
        comparison=compared, first_answered_by=("claude-sonnet-5-20260815",), prompt_identity="kr-1",
        other_reviewed_hash="h-other", held_because=("the second opinion disagreed",),
        resume_at="2026-10-20T11:00:00+00:00", failure_kind="instrument", failed_in="worker",
        worker_identity="w-code", diff_shown=True, tier="agent", evidence_kind="cut",
    )
    # A field left at its default reads the same whether the servicer carried it or dropped it.
    unset = queue.ReviewOutcome(request_fqn="", kind="")
    assert [f.name for f in dataclasses.fields(sent) if f.name != "cause"
            and getattr(sent, f.name) == getattr(unset, f.name)] == []

    def plain(value: object) -> object:
        return list(value) if isinstance(value, tuple) else value

    fields: dict[str, Any] = {
        f.name: plain(getattr(sent, f.name)) for f in dataclasses.fields(sent) if f.name != "comparison"
    }
    compared_fields: dict[str, Any] = {
        f.name: plain(getattr(compared, f.name)) for f in dataclasses.fields(compared)
    }
    wire = ClaimReviewOutcome(**fields, comparison=ClaimReviewComparison(**compared_fields))

    response = await GraphServiceImpl(repository=object()).record_claim_review_outcomes(  # type: ignore[arg-type]
        RecordClaimReviewOutcomesRequest(project_id="p", run_id="run-1", outcomes=[wire]),
    )

    assert recorded == [{"project_id": "p", "run_id": "run-1", "outcomes": [sent], "probes": False,
                         "orchestrator_identity": ""}]
    _same(REPORT, response, "report")


async def test_a_calibration_run_records_its_probes_and_closes_what_they_finished(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    settled: list[dict[str, Any]] = []

    async def settle(repo: object, **kwargs: Any) -> list[str]:  # noqa: ANN401
        settled.append(kwargs)
        return []

    monkeypatch.setattr(calibration, "settle_calibrations", settle)
    probe = "p::claim-review-probe/20261001T120000000000Z/3"

    await GraphServiceImpl(repository=object()).record_claim_review_outcomes(  # type: ignore[arg-type]
        RecordClaimReviewOutcomesRequest(project_id="p", run_id="run-1", probes=True, outcomes=[
            ClaimReviewOutcome(request_fqn=probe, kind=queue.OUTCOME_ANSWERED, answer_json="{}"),
        ]),
    )

    assert [call["probes"] for call in recorded] == [True]
    assert settled == [{"fqns": ["p::knowledge-review-calibration/20261001T120000000000Z"]}]


@pytest.mark.parametrize("request_", [
    RecordClaimReviewOutcomesRequest(run_id="r"),
    RecordClaimReviewOutcomesRequest(project_id="p"),
    RecordClaimReviewOutcomesRequest(project_id="p", run_id="r", outcomes=[
        ClaimReviewOutcome(request_fqn="x", kind="approved"),
    ]),
], ids=["no-project", "no-run", "unknown-outcome"])
async def test_a_malformed_record_is_refused(
    recorded: list[dict[str, Any]], request_: RecordClaimReviewOutcomesRequest,
) -> None:
    with pytest.raises(GRPCError) as refused:
        await GraphServiceImpl(repository=object()).record_claim_review_outcomes(request_)  # type: ignore[arg-type]

    assert refused.value.status == GRPCStatus.INVALID_ARGUMENT
    assert recorded == []


DUE_PROBES = [calibration.DueCalibration("p1", "p1::knowledge-review-calibration/20261001T120000000000Z", 7, 3)]
DUE = [
    queue.DueProject(
        project_id="p1", due=3, oldest_raised_at="2026-10-01T06:00:00+00:00", taken_today=40, requested=2,
    ),
    queue.DueProject(project_id="p2", due=1, oldest_raised_at="2026-10-01T07:00:00+00:00"),
]


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def due(repo: object, **kwargs: Any) -> list[queue.DueProject]:  # noqa: ANN401
        calls.append(kwargs)
        return DUE

    async def due_probes(repo: object, **kwargs: Any) -> list[calibration.DueCalibration]:  # noqa: ANN401
        calls.append({"probes": kwargs})
        return DUE_PROBES

    async def hold(repo: object, **kwargs: Any) -> queue.AccountHold | None:  # noqa: ANN401
        calls.append({"hold": kwargs})
        return HELD.pop() if HELD else None

    monkeypatch.setattr(queue, "due_claim_review_projects", due)
    monkeypatch.setattr(calibration, "due_calibration_probes", due_probes)
    monkeypatch.setattr(queue, "account_hold", hold)
    return calls


#: What `account_hold` answers on the next listing, when a test puts one here.
HELD: list[queue.AccountHold] = []


async def test_every_due_project_reaches_the_dispatch(asked: list[dict[str, Any]]) -> None:
    response = await GraphServiceImpl(repository=object()).list_due_claim_reviews(  # type: ignore[arg-type]
        ListDueClaimReviewsRequest(limit=5),
    )

    assert asked == [{"limit": 5}, {"probes": {"limit": 5}}, {"hold": {}}]
    assert (response.held_until, response.held_because) == ("", ""), "nothing holds the queue"
    assert len(response.projects) == len(DUE)
    assert [
        calibration.DueCalibration(c.project_id, c.calibration_fqn, c.due, c.requested) for c in response.calibrations
    ] == DUE_PROBES
    for i, (produced, carried) in enumerate(zip(DUE, response.projects, strict=True)):
        _same(produced, carried, f"projects[{i}]")


async def test_an_account_at_its_limit_reaches_the_dispatch_beside_the_work(
    asked: list[dict[str, Any]],
) -> None:
    """The hold travels with the listing, and the work is still listed: the queue reports, the
    dispatch decides (2026-10-13). Who met the limit (`run_id`, `project_id`) stays in the graph —
    the dispatch acts on the moment and says the cause, nothing else."""
    HELD.append(queue.AccountHold(
        until="2026-10-13T16:01:00+00:00", cause="at its limit until 7pm", run_id="r", project_id="p1",
    ))

    response = await GraphServiceImpl(repository=object()).list_due_claim_reviews(  # type: ignore[arg-type]
        ListDueClaimReviewsRequest(limit=5),
    )

    assert (response.held_until, response.held_because) == (
        "2026-10-13T16:01:00+00:00", "at its limit until 7pm",
    )
    assert len(response.projects) == len(DUE)


async def test_a_listing_without_room_is_refused(asked: list[dict[str, Any]]) -> None:
    with pytest.raises(GRPCError) as refused:
        await GraphServiceImpl(repository=object()).list_due_claim_reviews(  # type: ignore[arg-type]
            ListDueClaimReviewsRequest(limit=0),
        )

    assert refused.value.status == GRPCStatus.INVALID_ARGUMENT
    assert asked == []


QUEUE = queue.ReviewQueue(
    waiting=40, probes_waiting=3, taken_today=100, probes_today=7, paused_at="", requested=32,
    read_waiting=17, read_window_days=14, waiting_code=25, waiting_pairs=15,
    taken_today_code=60, taken_today_pairs=33,
)


async def test_the_queue_a_settings_page_reads_arrives_field_for_field(monkeypatch: pytest.MonkeyPatch) -> None:
    async def read(repo: object, *, project_id: str, now: datetime) -> queue.ReviewQueue:
        assert project_id == "p"
        assert now.utcoffset() == timedelta(0)
        return QUEUE

    monkeypatch.setattr(queue, "knowledge_review_queue", read)

    response = await GraphServiceImpl(repository=object()).get_knowledge_review_queue(  # type: ignore[arg-type]
        GetKnowledgeReviewQueueRequest(project_id="p"),
    )

    _same(QUEUE, response, "queue")


@pytest.mark.requirement("R-KR-53")
class TestAPersonAsksForReviews:
    ANSWER = queue.RequestedReviews(requested=["p::knowledge/note/a"], not_waiting=["p::knowledge/note/b"])

    @pytest.fixture
    def requested(self, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []

        async def request(repo: object, **kwargs: Any) -> queue.RequestedReviews:  # noqa: ANN401
            calls.append(kwargs)
            return self.ANSWER

        monkeypatch.setattr(queue, "request_claim_reviews", request)
        return calls

    async def test_the_request_reaches_the_queue_and_its_answer_comes_back(
        self, requested: list[dict[str, Any]],
    ) -> None:
        response = await GraphServiceImpl(repository=object()).request_claim_reviews(  # type: ignore[arg-type]
            RequestClaimReviewsRequest(
                project_id="p", entry_fqns=["p::knowledge/note/a", "p::knowledge/note/b"], requested_by="u-7",
            ),
        )

        assert requested == [{
            "project_id": "p", "entry_fqns": ["p::knowledge/note/a", "p::knowledge/note/b"], "requested_by": "u-7",
        }]
        _same(self.ANSWER, response, "requested")

    @pytest.mark.parametrize("request_", [
        RequestClaimReviewsRequest(entry_fqns=["e"], requested_by="u"),
        RequestClaimReviewsRequest(project_id="p", entry_fqns=["e"]),
    ], ids=["no-project", "nobody-asked"])
    async def test_a_request_without_its_project_or_its_asker_is_refused(
        self, requested: list[dict[str, Any]], request_: RequestClaimReviewsRequest,
    ) -> None:
        with pytest.raises(GRPCError) as refused:
            await GraphServiceImpl(repository=object()).request_claim_reviews(request_)  # type: ignore[arg-type]

        assert refused.value.status == GRPCStatus.INVALID_ARGUMENT
        assert requested == []

    async def test_too_many_entries_are_refused_with_the_queue_s_words(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The cap is the domain's own: the servicer carries its sentence, it does not restate it."""
        monkeypatch.setattr(queue, "REQUESTED_REVIEWS_MAX", 2)

        with pytest.raises(GRPCError) as refused:
            await GraphServiceImpl(repository=object()).request_claim_reviews(  # type: ignore[arg-type]
                RequestClaimReviewsRequest(project_id="p", entry_fqns=["a", "b", "c"], requested_by="u"),
            )

        assert refused.value.status == GRPCStatus.INVALID_ARGUMENT
        assert "at most 2" in str(refused.value.message)
