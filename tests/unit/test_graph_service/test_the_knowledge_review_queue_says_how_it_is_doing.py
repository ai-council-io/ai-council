"""The knowledge-review queue says how it is doing, per project (ADR-195, KC-2.9, R-KR-36).

`review_health` reads the queue's own requests and decides, per project, one of four states:
- ``idle`` — nothing waits;
- ``working`` — requests wait and runs are taking them;
- ``waiting_for_worker`` — the last run that wrote on a waiting request could not reach the reviewer
  (no host worker took the job, or the one that did is older than this release), and no run of the
  project has reached one since (KR-21): the review is not working, and the state carries the run's
  own sentence (R-KR-36);
- ``paused`` — the project switched its knowledge review off (KC-2.18).

There is no deadline and no wait alarm (KC-2.21, R-KR-34 and R-KR-35 withdrawn): a daily budget can
make requests wait by design, so how long the oldest has waited is reported and never judged. A
waiting request raised before event times were written is timed from when the sweep raised it —
said by `timed_from_raise`, not hidden.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS
from graph_service.domain.claim_carry import CARRY_MEASURABLE_AT, CarryAgreement
from graph_service.domain.claim_review_queue import (
    HEALTH_IDLE,
    HEALTH_PAUSED,
    HEALTH_STATES,
    HEALTH_WAITING_FOR_WORKER,
    HEALTH_WORKING,
    WAITING_FOR_RETRY,
    WAITING_FOR_WORKER,
    review_health,
    with_carry,
)

pytestmark = pytest.mark.requirement("R-KR-36")

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
P, Q = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


def _ago(**delta: float) -> str:
    return (NOW - timedelta(**delta)).isoformat()


def _row(project: str = P, status: str = "pending", **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    row: dict[str, Any] = {
        "project_id": project, "status": status, "event_at": _ago(minutes=20), "raised_at": _ago(minutes=20),
        "ended_at": None, "waiting_for": None, "cause": None, "cause_at": None, "task": "code",
    }
    row.update(fields)
    return row


def _one(rows: list[dict[str, Any]], project: str = P) -> Any:  # noqa: ANN401
    [health] = [h for h in review_health(rows, NOW) if h.project_id == project]
    return health


class TestTheStateOfAProject:
    def test_a_project_with_nothing_waiting_is_idle_even_with_history(self) -> None:
        health = _one([_row(status="answered", ended_at=_ago(minutes=5))])
        assert (health.state, health.waiting) == (HEALTH_IDLE, 0)

    def test_requests_waiting_are_working(self) -> None:
        health = _one([_row(), _row(status="leased")])
        assert (health.state, health.waiting, health.leased) == (HEALTH_WORKING, 2, 1)

    def test_a_worker_the_last_run_could_not_reach_says_the_review_is_not_working(self) -> None:
        said = "OutOfBandWorkerOutOfDate: the agent-job-worker … restart it from this release"
        health = _one([
            _row(waiting_for=WAITING_FOR_RETRY, cause="older failure", cause_at=_ago(minutes=50)),
            _row(waiting_for=WAITING_FOR_WORKER, cause=said, cause_at=_ago(minutes=5)),
        ])
        assert health.state == HEALTH_WAITING_FOR_WORKER
        assert health.state_reason == said
        assert (health.waiting_for_worker, health.waiting_to_retry) == (1, 1)

    def test_a_later_word_that_is_not_about_the_worker_wins(self) -> None:
        health = _one([
            _row(waiting_for=WAITING_FOR_WORKER, cause="no worker", cause_at=_ago(minutes=50)),
            _row(waiting_for=WAITING_FOR_RETRY, cause="the reviewer gave no answer", cause_at=_ago(minutes=5)),
        ])
        assert health.state == HEALTH_WORKING, "the latest run reached the reviewer"

    def test_a_long_wait_is_not_a_fault(self) -> None:
        """KC-2.21: no deadline, no stall — a request that waited days is still the queue at work."""
        health = _one([
            _row(event_at=_ago(days=3), waiting_for=WAITING_FOR_RETRY, cause="the gateway answered 503",
                 cause_at=_ago(minutes=30)),
        ])
        assert (health.state, health.state_reason) == (HEALTH_WORKING, "")
        assert health.oldest_event_at == _ago(days=3)

    def test_the_states_are_the_four_and_no_stall(self) -> None:
        assert set(HEALTH_STATES) == {HEALTH_IDLE, HEALTH_WORKING, HEALTH_WAITING_FOR_WORKER, HEALTH_PAUSED}


class TestAMarkStandsUntilARunReachesAReviewerAfterIt:
    """KR-21: "no run reached a reviewer" is a fact about one request's last attempt. It speaks for
    the project only while nothing the project's runs took has ended since — a budget and a queue
    order can leave the marked request at the back for days while every run in between answers.

    The live case: ai_council, 15 requests marked 2026-10-17 at the tail of the queue, 129 answers
    since, and section 07 said "Not working" for eleven days.
    """

    NO_WORKER = "OutOfBandUnreached: no agent-job-worker took run_knowledge_review within 60 s"

    def test_a_mark_followed_by_an_answer_reads_as_working(self) -> None:
        health = _one([
            _row(waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=_ago(days=6)),
            _row(),
            _row(status="answered", ended_at=_ago(minutes=5)),
        ])

        assert (health.state, health.state_reason) == (HEALTH_WORKING, "")
        assert (health.waiting, health.waiting_for_worker, health.waiting_to_retry) == (2, 0, 0), (
            "the stale mark waits for the budget like the rest"
        )

    def test_a_mark_after_the_last_ending_says_the_review_is_not_working(self) -> None:
        """Control: the same rows, the order of the two moments swapped."""
        health = _one([
            _row(status="answered", ended_at=_ago(days=6)),
            _row(waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=_ago(minutes=5)),
            _row(),
        ])

        assert (health.state, health.state_reason) == (HEALTH_WAITING_FOR_WORKER, self.NO_WORKER)
        assert health.waiting_for_worker == 1

    def test_a_mark_with_nothing_ended_stands(self) -> None:
        """Nothing proves a run reached a reviewer, so the run's word is the project's state."""
        health = _one([_row(waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=_ago(days=6))])

        assert (health.state, health.waiting_for_worker) == (HEALTH_WAITING_FOR_WORKER, 1)

    def test_an_ending_at_the_moment_of_the_mark_is_not_a_reviewer_reached_since(self) -> None:
        at = _ago(minutes=5)
        health = _one([
            _row(waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=at),
            _row(status="answered", ended_at=at),
        ])

        assert (health.state, health.waiting_for_worker) == (HEALTH_WAITING_FOR_WORKER, 1)

    def test_of_two_marks_only_the_one_after_the_last_ending_stands(self) -> None:
        health = _one([
            _row(waiting_for=WAITING_FOR_WORKER, cause="the old word", cause_at=_ago(hours=3)),
            _row(status="answered", ended_at=_ago(hours=2)),
            _row(waiting_for=WAITING_FOR_WORKER, cause="the new word", cause_at=_ago(minutes=5)),
        ])

        assert (health.state, health.state_reason) == (HEALTH_WAITING_FOR_WORKER, "the new word")
        assert health.waiting_for_worker == 1

    @pytest.mark.parametrize("ending", ["answered", "refused", "could_not_review", "failed"])
    def test_every_ending_a_run_writes_is_a_reviewer_reached(self, ending: str) -> None:
        health = _one([
            _row(waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=_ago(hours=1)),
            _row(status=ending, ended_at=_ago(minutes=5)),
        ])

        assert (health.state, health.waiting_for_worker) == (HEALTH_WORKING, 0)

    def test_another_project_s_answer_proves_nothing_here(self) -> None:
        healths = {h.project_id: h for h in review_health([
            _row(project=P, waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=_ago(hours=1)),
            _row(project=Q, status="answered", ended_at=_ago(minutes=5)),
        ], NOW)}

        assert (healths[P].state, healths[P].waiting_for_worker) == (HEALTH_WAITING_FOR_WORKER, 1)
        assert healths[Q].state == HEALTH_IDLE

    def test_an_ending_the_window_no_longer_holds_is_not_read(self) -> None:
        """The health reads endings inside its window only (`HEALTH_WINDOW`): reached inside it."""
        health = _one([
            _row(waiting_for=WAITING_FOR_WORKER, cause=self.NO_WORKER, cause_at=_ago(days=9)),
            _row(status="answered", ended_at=_ago(days=8)),
        ])

        assert (health.state, health.waiting_for_worker, health.verdicts) == (
            HEALTH_WAITING_FOR_WORKER, 1, 0,
        )

    def test_the_rows_the_rule_reads_are_the_rows_the_store_is_asked_for(self) -> None:
        """Every key these fixtures stand in for is one the health read projects: the project its record is
        answered under, and a field the statement collects into each row (KR-45)."""
        from graph_service.domain.claim_review_queue import HEALTH_ROW_FIELDS, HEALTH_ROWS_CYPHER

        collected = ", ".join(expression for _, expression in HEALTH_ROW_FIELDS)
        assert f"RETURN r.project_id AS project_id, collect([{collected}]) AS rows" in HEALTH_ROWS_CYPHER
        assert list(_row()) == ["project_id", *(key for key, _ in HEALTH_ROW_FIELDS)]


class TestWhatWaitsIsCountedByKind:
    """KR-23: a code task (does the entry still hold against its code) and a pair (do two entries say the
    same) are different work for one budget, and the panel says how many of each wait."""

    def test_waiting_requests_are_counted_by_kind_and_together_are_what_waits(self) -> None:
        rows = [
            _row(task="code"), _row(task="code", status="leased"),
            _row(task="pair"), _row(task="pair"), _row(task="pair"),
            _row(task="pair", status="answered", ended_at=_ago(minutes=5)),
        ]

        health = _one(rows)

        assert (health.waiting, health.waiting_code, health.waiting_pairs) == (5, 2, 3)

    def test_a_request_raised_before_tasks_were_named_is_a_code_task(self) -> None:
        health = _one([_row(task=None)])

        assert (health.waiting_code, health.waiting_pairs) == (1, 0)


@pytest.mark.requirement("R-KR-52")
class TestAProjectSwitchedOff:
    """KC-2.18: a project whose knowledge review is switched off says so — nothing is meant to take
    what waits."""

    def test_a_switched_off_project_is_paused(self) -> None:
        rows = [_row(event_at=_ago(hours=9)), _row()]

        [health] = review_health(rows, NOW, paused={P: _ago(hours=8)})

        assert (health.state, health.waiting) == (HEALTH_PAUSED, 2)
        assert "switched off" in health.state_reason

    def test_a_switched_off_project_with_nothing_waiting_is_still_said_to_be_off(self) -> None:
        [health] = review_health([], NOW, paused={P: _ago(hours=1)})

        assert health.state == HEALTH_PAUSED

    def test_another_project_keeps_its_own_state(self) -> None:
        """Control: the pause is the project's, not the installation's."""
        rows = [_row(project=Q, event_at=_ago(hours=9))]

        healths = {h.project_id: h for h in review_health(rows, NOW, paused={P: _ago(hours=1)})}

        assert (healths[P].state, healths[Q].state) == (HEALTH_PAUSED, HEALTH_WORKING)


class TestTheOldestWait:
    def test_the_oldest_waiting_request_is_named_by_its_event_and_its_last_word(self) -> None:
        health = _one([
            _row(event_at=_ago(minutes=30)),
            _row(event_at=_ago(minutes=90), cause="the reviewer refused", cause_at=_ago(minutes=10)),
        ])
        assert (health.oldest_event_at, health.oldest_cause) == (_ago(minutes=90), "the reviewer refused")

    def test_a_request_without_an_event_time_is_timed_from_its_raise_and_counted(self) -> None:
        health = _one([_row(event_at=None, raised_at=_ago(hours=6))])
        assert health.oldest_event_at == _ago(hours=6)
        assert health.timed_from_raise == 1

    def test_only_a_waiting_request_is_counted_as_timed_from_its_raise(self) -> None:
        """The count qualifies the oldest wait — an ended request has no wait to qualify."""
        health = _one([
            _row(status="answered", event_at=None, raised_at=_ago(hours=3), ended_at=_ago(hours=2)),
            _row(event_at=None, raised_at=_ago(hours=1)),
        ])
        assert (health.verdicts, health.timed_from_raise) == (1, 1)


class TestTheVerdictsOfTheWindow:
    def test_verdicts_of_the_window_are_counted(self) -> None:
        health = _one([
            _row(status="answered", event_at=_ago(hours=2), ended_at=_ago(hours=1, minutes=30)),
            _row(status="answered", event_at=_ago(hours=3), ended_at=_ago(minutes=30)),
        ])
        assert health.verdicts == 2

    def test_a_verdict_outside_the_window_is_not_counted(self) -> None:
        health = _one([_row(status="answered", event_at=_ago(days=9), ended_at=_ago(days=8))])
        assert health.verdicts == 0

    def test_other_endings_are_counted_beside_and_not_as_verdicts(self) -> None:
        health = _one([
            _row(status="refused", ended_at=_ago(hours=1)),
            _row(status="could_not_review", ended_at=_ago(hours=1)),
            _row(status="failed", ended_at=_ago(hours=1)),
        ])
        assert (health.verdicts, health.closed, health.failed) == (0, 2, 1)

    def test_the_queue_declares_no_deadline_and_no_alarm(self) -> None:
        """KC-2.21: R-KR-34 and R-KR-35 are withdrawn — the module names neither number."""
        from graph_service.domain import claim_review_queue

        assert not {"VERDICT_TARGET", "WAIT_ALARM"} & set(vars(claim_review_queue))


class TestWhatTheCarryDid:
    """KR-12: verdicts carried without a model inside the window, and how the holdouts agreed — the
    numbers section 07 shows, and the pause read by the same rule the sweep marks by."""

    def test_each_project_is_told_what_was_carried_and_how_its_holdouts_agreed(self) -> None:
        healths = with_carry(
            review_health([_row(project=P)], NOW),
            [{"project_id": P, "carried": 3}, {"project_id": Q, "carried": 1}],
            {P: CarryAgreement(answered=40, agreed=35)},
            NOW,
        )

        by_project = {h.project_id: h for h in healths}
        busy, quiet = by_project[P], by_project[Q]
        assert (busy.carried, busy.carry_holdouts_answered, busy.carry_holdouts_agreed) == (3, 40, 35)
        assert (busy.carry_agreement, busy.carry_paused) == (35 / 40, True)
        assert (quiet.carried, quiet.carry_agreement, quiet.carry_paused) == (1, None, False), (
            "a project whose only news is a carry is listed, and judged by nothing"
        )

    def test_a_share_of_too_few_holdouts_is_no_share(self) -> None:
        [health] = with_carry(
            review_health([_row(project=P)], NOW), [],
            {P: CarryAgreement(answered=CARRY_MEASURABLE_AT - 1, agreed=0)}, NOW,
        )

        assert (health.carry_holdouts_answered, health.carry_agreement, health.carry_paused) == (
            CARRY_MEASURABLE_AT - 1, None, False,
        )


def test_each_project_answers_for_itself() -> None:
    rows = [_row(project=P), _row(project=Q, status="answered", ended_at=_ago(minutes=5))]
    states = {h.project_id: h.state for h in review_health(rows, NOW)}
    assert states == {P: HEALTH_WORKING, Q: HEALTH_IDLE}


# --- the RPC carries every field the domain decided ---------------------------------------------


#: A set's draw-time record for KR-18 — what a new set may carry — is internal, and the wire does
#: not carry it.
INTERNAL_STANDING_FIELDS = {"prompt_parts"}


async def test_every_field_of_a_project_s_health_reaches_the_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dataclasses

    from ai_council_proto.ai_council.graph.v1 import GetKnowledgeReviewHealthRequest
    from graph_service.domain import claim_review_calibration, claim_review_queue
    from graph_service.servicer import GraphServiceImpl

    busy = claim_review_queue.ProjectReviewHealth(
        project_id=P, state=HEALTH_WAITING_FOR_WORKER, state_reason="no worker took it", waiting=3,
        leased=1, waiting_for_worker=2, waiting_to_retry=1, oldest_event_at=_ago(hours=4),
        oldest_cause="the gateway answered 503", latest_cause="no worker took it",
        latest_cause_at=_ago(minutes=5), timed_from_raise=1, verdicts=4,
        closed=2, failed=1, compared=10, agreed=9,
        carried=3, carry_holdouts_answered=40, carry_holdouts_agreed=35, carry_paused=True,
        waiting_code=2, waiting_pairs=1, probes_waiting=5, taken_today_code=7, taken_today_pairs=8,
        checks_pending=4, checks_pending_at=_ago(minutes=50), oversized_entries=3, oversized_at=_ago(minutes=40),
    )
    quiet = dataclasses.replace(
        busy, project_id=Q, state=HEALTH_IDLE, verdicts=0, compared=0,
        agreed=0, carry_holdouts_answered=0, carry_holdouts_agreed=0, checks_pending=None, checks_pending_at="",
        oversized_entries=None, oversized_at="",
    )

    async def health(repo: object, *, now: datetime | None = None) -> list[Any]:
        del repo, now
        return [busy, quiet]

    measured = claim_review_queue.CalibrationStanding(
        state=claim_review_queue.CALIBRATION_DONE, reason="r", probes=420, answered=410, unanswered=10,
        replaced=58, named=50, named_other=3, unreplaced=352, claimed=2, change_share=0.018,
        tpr_lower=0.78, fpr_upper=0.017, precision_lower=0.45, prompt_identity="kr-1", model="claude-sonnet-5",
        finished_at=_ago(minutes=30), live_prompt_identity="kr-1", live_model="claude-sonnet-5",
    )

    async def attach(repo: object, healths: list[Any], *, now: datetime | None = None) -> list[Any]:
        del repo, now
        return [dataclasses.replace(h, calibration=measured) if h.project_id == P else h for h in healths]

    monkeypatch.setattr(claim_review_queue, "knowledge_review_health", health)
    monkeypatch.setattr(claim_review_calibration, "attach_calibrations", attach)
    busy = dataclasses.replace(busy, calibration=measured)

    response = await GraphServiceImpl(repository=object()).get_knowledge_review_health(  # type: ignore[arg-type]
        GetKnowledgeReviewHealthRequest(),
    )

    wire_busy, wire_quiet = response.projects
    for name in (f.name for f in dataclasses.fields(busy) if f.name != "calibration"):
        assert getattr(wire_busy, name) == getattr(busy, name), name
    # R-KR-20: the measurement of the reviewer travels as decided, field by field.
    for name in (f.name for f in dataclasses.fields(measured)):
        if name in INTERNAL_STANDING_FIELDS:
            assert not hasattr(wire_busy.calibration, name), name
            continue
        assert getattr(wire_busy.calibration, name) == getattr(measured, name), name
    assert wire_quiet.calibration is None
    assert response.precision_confidence == claim_review_queue.PRECISION_CONFIDENCE
    assert not {"agreement_floor", "precision_floor"} & set(response.to_dict(include_default_values=True)), (
        "no floor gates a mark since KC-2.19 (retired on the wire)"
    )
    wire = response.to_dict(include_default_values=True)
    assert not {"target_seconds", "alarm_seconds"} & set(wire), "no deadline since KC-2.21"
    assert not {"over_alarm", "verdicts_within_target", "share_within_target"} & set(wire["projects"][0])
    # R-KR-19: the share of agreeing second opinions and its bound.
    assert (wire_busy.agreement, wire_busy.agreement_lower_bound) == (
        0.9, busy.agreement_lower_bound,
    )
    assert (wire_quiet.agreement, wire_quiet.agreement_lower_bound) == (None, None), (
        "nothing compared is not a share of zero"
    )
    # KR-12: the holdouts' agreement travels as the rule decided it — none for too few.
    assert (wire_busy.carry_agreement, wire_quiet.carry_agreement) == (35 / 40, None)
    # KR-37: the number of the last pass travels with its time; a project no pass measured is unset, not 0.
    assert (wire_quiet.checks_pending, wire_quiet.checks_pending_at) == (None, ""), "not measured is not zero"
    assert "checksPending" not in response.to_dict()["projects"][1], "an unset count is absent on the wire"
    # KR-49: the count of entries too long for one review travels the same way, beside the bound it counts beyond.
    assert (wire_busy.oversized_entries, wire_busy.oversized_at) == (3, busy.oversized_at)
    assert (wire_quiet.oversized_entries, wire_quiet.oversized_at) == (None, ""), "not measured is not zero"
    assert "oversizedEntries" not in response.to_dict()["projects"][1], "an unset count is absent on the wire"
    assert response.entry_max_chars == ENTRY_MAX_CHARS
    assert response.window_seconds == 7 * 24 * 3600
    assert response.as_of


@pytest.mark.requirement("R-KR-39")
async def test_each_reviewer_s_measurement_reaches_the_wire_with_who_answers_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dataclasses

    from ai_council_proto.ai_council.graph.v1 import ListKnowledgeReviewCalibrationsRequest
    from graph_service.domain import claim_review_calibration, claim_review_queue
    from graph_service.servicer import GraphServiceImpl

    sonnet = claim_review_queue.CalibrationStanding(
        state=claim_review_queue.CALIBRATION_DONE, probes=325, answered=320, unanswered=5, replaced=53,
        named=40, named_other=2, unreplaced=267, claimed=1, change_share=0.018, tpr_lower=0.62,
        fpr_upper=0.017, precision_lower=0.41, prompt_identity="kr-1", model="claude-sonnet-5",
        finished_at=_ago(minutes=30),
    )
    opus = dataclasses.replace(sonnet, model="claude-opus-5-5", tpr_lower=None, precision_lower=None)
    asked: list[str] = []

    async def calibrations(repo: object, project_id: str, *, now: datetime | None = None) -> Any:  # noqa: ANN401
        del repo, now
        asked.append(project_id)
        return [sonnet, opus], claim_review_calibration.LiveReviewer(
            prompt_identity="kr-1", model="claude-sonnet-5",
        )

    monkeypatch.setattr(claim_review_calibration, "project_calibrations", calibrations)

    response = await GraphServiceImpl(repository=object()).list_knowledge_review_calibrations(  # type: ignore[arg-type]
        ListKnowledgeReviewCalibrationsRequest(project_id=P),
    )

    assert asked == [P]
    assert (response.live_prompt_identity, response.live_model) == ("kr-1", "claude-sonnet-5")
    for wire, standing in zip(response.calibrations, (sonnet, opus), strict=True):
        for name in (f.name for f in dataclasses.fields(standing)):
            if name in INTERNAL_STANDING_FIELDS:
                assert not hasattr(wire, name), name
                continue
            assert getattr(wire, name) == getattr(standing, name), name
    assert response.calibrations[1].precision_lower is None, "not measured is not a precision of zero"


async def test_a_measurement_list_needs_its_project() -> None:
    from ai_council_proto.ai_council.graph.v1 import ListKnowledgeReviewCalibrationsRequest
    from graph_service.servicer import GraphServiceImpl
    from grpclib import GRPCError
    from grpclib.const import Status

    with pytest.raises(GRPCError) as refused:
        await GraphServiceImpl(repository=object()).list_knowledge_review_calibrations(  # type: ignore[arg-type]
            ListKnowledgeReviewCalibrationsRequest(),
        )
    assert refused.value.status is Status.INVALID_ARGUMENT

