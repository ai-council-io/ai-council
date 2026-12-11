"""A project controls how its tickets are distilled, in its own settings (KC-2.18, R-KR-52, R-KR-53).

Pinned against the real servicer, with a settings store and a queue reader standing in for
state-service:

1. a project that set nothing is distilled, by the installation's first model, with no limit;
2. a change writes only what it names — switching off keeps the model and the budget;
3. the model is one the installation offers; a budget is a positive number, 0 removes it;
4. a stored value nobody can use is refused by name and comes back as stored, never replaced;
5. the queue is read beside the settings for the UTC day, and a queue it could not read is said,
   not zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetTicketDistillSettingsRequest,
    SetTicketDistillSettingsRequest,
)
from ai_council_proto.ai_council.state.v1 import GetTicketDistillQueueResponse
from grpclib import GRPCError
from grpclib.const import Status
from review_service.domain.review_settings import ReviewerOffer, ReviewModel, UnusableReviewSettingsError
from review_service.domain.ticket_distill_settings import (
    TicketQueue,
    read_ticket_distiller,
    with_ticket_changes,
)
from review_service.servicer import ReviewServicer
from review_service.ticket_queues import StateTicketQueues

pytestmark = pytest.mark.requirement("R-KR-52", "R-KR-53")

PID = "11111111-2222-3333-4444-555555555555"
OFFER = ReviewerOffer(models=(
    ReviewModel(id="claude-sonnet-5", label="Sonnet 5"),
    ReviewModel(id="claude-opus-5-5", label="Opus 5.5"),
))


class _Settings:
    def __init__(self, blob: Mapping[str, object] | None = None) -> None:
        self.blob: dict[str, object] = dict(blob or {})
        self.writes: list[tuple[str, str, dict[str, object]]] = []

    async def read(self, project_id: str) -> Mapping[str, object]:
        del project_id
        return self.blob

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]:
        self.writes.append((project_id, section, dict(value)))
        self.blob[section] = dict(value)
        return self.blob


class _Queues:
    def __init__(self, queue: TicketQueue | None = None, *, fails: Exception | None = None) -> None:
        self.queue = queue or TicketQueue(waiting=40, spent_today=6)
        self.fails = fails

    async def of(self, project_id: str) -> TicketQueue:
        del project_id
        if self.fails is not None:
            raise self.fails
        return self.queue


def _servicer(settings: _Settings, queues: _Queues | None = None) -> ReviewServicer:
    return ReviewServicer(
        reader=object(),  # type: ignore[arg-type]
        project_settings=settings, offer=OFFER,
        ticket_queues=queues if queues is not None else _Queues(),
    )


class TestWhatAProjectThatSetNothingGets:
    def test_distilled_by_the_installation_s_first_model_with_no_limit(self) -> None:
        distiller = read_ticket_distiller({}, OFFER)

        assert (distiller.model, distiller.chosen, distiller.enabled, distiller.daily_budget) == (
            "claude-sonnet-5", False, True, None,
        )

    async def test_the_page_says_so_with_the_queue(self) -> None:
        answer = await _servicer(_Settings()).get_ticket_distill_settings(
            GetTicketDistillSettingsRequest(project_id=PID),
        )

        assert (answer.model, answer.chosen, answer.enabled, answer.daily_budget) == (
            "claude-sonnet-5", False, True, None,
        )
        assert [(m.id, m.is_default) for m in answer.models] == [
            ("claude-sonnet-5", True), ("claude-opus-5-5", False),
        ]
        assert (answer.queue.waiting, answer.queue.spent_today, answer.queue.budget_left) == (40, 6, None)
        assert answer.queue.probes_waiting is None, "tickets have no probes — absent, not zero"
        assert answer.queue.resets_at == "00:00 UTC"


class TestAChangeWritesOnlyWhatItNames:
    async def test_switching_off_keeps_the_model_and_the_budget(self) -> None:
        settings = _Settings({"ticket_distill": {"model": "claude-opus-5-5", "daily_budget": 25}})

        answer = await _servicer(settings).set_ticket_distill_settings(
            SetTicketDistillSettingsRequest(project_id=PID, enabled=False),
        )

        assert settings.writes == [(PID, "ticket_distill", {
            "model": "claude-opus-5-5", "daily_budget": 25, "enabled": False,
        })]
        assert (answer.enabled, answer.model, answer.daily_budget) == (False, "claude-opus-5-5", 25)
        assert answer.queue.budget_left == 19

    async def test_a_budget_of_zero_removes_the_limit_and_switching_on_stores_nothing(self) -> None:
        settings = _Settings({"ticket_distill": {"daily_budget": 25, "enabled": False}})

        answer = await _servicer(settings).set_ticket_distill_settings(
            SetTicketDistillSettingsRequest(project_id=PID, daily_budget=0, enabled=True),
        )

        assert settings.writes[-1][2] == {}
        assert (answer.daily_budget, answer.enabled) == (None, True)

    async def test_the_knowledge_review_section_is_not_touched(self) -> None:
        settings = _Settings({"knowledge_review": {"enabled": False}})

        await _servicer(settings).set_ticket_distill_settings(
            SetTicketDistillSettingsRequest(project_id=PID, model="claude-opus-5-5"),
        )

        assert [section for _, section, _ in settings.writes] == ["ticket_distill"]
        assert settings.blob["knowledge_review"] == {"enabled": False}


class TestWhatCannotBeStored:
    @pytest.mark.parametrize("model", ["claude-opus-4", "opus"])
    def test_a_model_the_installation_does_not_offer(self, model: str) -> None:
        with pytest.raises(UnusableReviewSettingsError, match="not offered"):
            with_ticket_changes({}, offer=OFFER, model=model)

    async def test_a_negative_budget_is_refused_and_nothing_written(self) -> None:
        settings = _Settings()

        with pytest.raises(GRPCError) as refused:
            await _servicer(settings).set_ticket_distill_settings(
                SetTicketDistillSettingsRequest(project_id=PID, daily_budget=-1),
            )

        assert (refused.value.status, settings.writes) == (Status.INVALID_ARGUMENT, [])


class TestAStoredValueNobodyCanUse:
    @pytest.mark.parametrize(("stored", "says"), [
        ({"model": "claude-opus-4"}, "claude-opus-4"),
        ({"daily_budget": 0}, "daily budget"),
        ({"enabled": "no"}, "distilled"),
    ])
    async def test_is_refused_by_name_and_shown_as_stored(self, stored: dict[str, object], says: str) -> None:
        with pytest.raises(UnusableReviewSettingsError, match=says):
            read_ticket_distiller({"ticket_distill": stored}, OFFER)

        answer = await _servicer(_Settings({"ticket_distill": stored})).get_ticket_distill_settings(
            GetTicketDistillSettingsRequest(project_id=PID),
        )
        assert says in answer.unusable_reason
        assert "Settings > Ticket distillation" in answer.unusable_reason

    async def test_a_stored_model_is_shown_as_stored_not_replaced(self) -> None:
        answer = await _servicer(_Settings({"ticket_distill": {"model": "claude-opus-4"}})) \
            .get_ticket_distill_settings(GetTicketDistillSettingsRequest(project_id=PID))

        assert (answer.model, answer.chosen) == ("claude-opus-4", True)


class TestTheQueue:
    async def test_a_queue_that_could_not_be_read_is_said_and_never_zero(self) -> None:
        answer = await _servicer(_Settings(), _Queues(fails=ConnectionError("state-service is restarting"))) \
            .get_ticket_distill_settings(GetTicketDistillSettingsRequest(project_id=PID))

        assert (answer.queue.waiting, answer.queue.spent_today, answer.queue.budget_left) == (None, None, None)
        assert "state-service is restarting" in answer.queue.unknown_reason
        assert answer.model, "the settings themselves still answer"

    async def test_the_reader_asks_state_service_for_the_utc_day_it_is_in(self) -> None:
        asked: list[object] = []

        class _State:
            async def get_ticket_distill_queue(self, request: object) -> GetTicketDistillQueueResponse:
                asked.append(request)
                return GetTicketDistillQueueResponse(pending=4, handed_since=2)

        reader = StateTicketQueues(
            _State(),  # type: ignore[arg-type]
            clock=lambda: datetime(2026, 10, 7, 23, 59, tzinfo=UTC),
        )

        queue = await reader.of(PID)

        assert queue == TicketQueue(waiting=4, spent_today=2)
        [request] = asked
        assert request.project_id == PID  # type: ignore[attr-defined]
        assert request.since.seconds == int(datetime(2026, 10, 7, tzinfo=UTC).timestamp())  # type: ignore[attr-defined]
