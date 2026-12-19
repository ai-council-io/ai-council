"""A project controls its knowledge review in its own settings (KC-2.18, R-KR-38, R-KR-52, R-KR-53).

Pinned against the real servicer, with a settings store and readers standing in for state-service
and graph-service:

1. a project that set nothing is reviewed, with no second opinion and the installation's own
   daily budget — a finite one since KR-6, and the page says it is the default;
2. a change writes only what it names — saving the model keeps the switch, the budget and the
   second opinion as they were;
3. the second opinion is one model the installation offers, of another family than the reviewer,
   or none; a budget is a positive number, 0 goes back to the installation's default, and "no
   limit" is a choice of its own (KR-6);
4. a stored value nobody can use is refused by name and comes back as stored, never replaced;
5. the page reads the queue beside the settings, and a queue it could not read is said, not zero.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from ai_council_proto.ai_council.graph.v1 import GetKnowledgeReviewQueueRequest, KnowledgeReviewQueue
from ai_council_proto.ai_council.review.v1 import (
    GetKnowledgeReviewSettingsRequest,
    SetKnowledgeReviewSettingsRequest,
)
from ai_council_shared.work_budget import (
    BUDGET_SOURCE_CHOSEN,
    BUDGET_SOURCE_DEFAULT,
    BUDGET_SOURCE_UNLIMITED,
    KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
)
from grpclib import GRPCError
from grpclib.const import Status
from review_service.domain.knowledge_review_settings import (
    KnowledgeQueue,
    Measurements,
    read_knowledge_reviewer,
    with_changes,
)
from review_service.domain.review_settings import ReviewerOffer, ReviewModel, UnusableReviewSettingsError
from review_service.domain.ticket_distill_settings import read_ticket_distiller
from review_service.knowledge_measurements import GraphKnowledgeQueues
from review_service.servicer import ReviewServicer

pytestmark = pytest.mark.requirement("R-KR-52", "R-KR-53", "R-KR-38")

PID = "11111111-2222-3333-4444-555555555555"
OFFER = ReviewerOffer(models=(
    ReviewModel(id="claude-sonnet-5", label="Sonnet 5"),
    ReviewModel(id="claude-opus-5-5", label="Opus 5.5"),
    ReviewModel(id="claude-haiku-4-5-20251001", label="Haiku 4.5"),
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


class _NothingMeasured:
    async def of(self, project_id: str) -> Measurements:
        del project_id
        return Measurements()


class _Queues:
    def __init__(self, queue: KnowledgeQueue | None = None, *, fails: Exception | None = None) -> None:
        self.queue = queue or KnowledgeQueue(
            waiting=12, probes_waiting=0, spent_today=7, probes_today=2, requested=5,
            read_waiting=4, read_window_days=14,
        )
        self.fails = fails

    async def of(self, project_id: str, *, include_diagnostics: bool = False) -> KnowledgeQueue:
        del project_id, include_diagnostics
        if self.fails is not None:
            raise self.fails
        return self.queue


def _servicer(settings: _Settings, queues: _Queues | None = None) -> ReviewServicer:
    return ReviewServicer(
        reader=object(),  # type: ignore[arg-type]
        project_settings=settings, offer=OFFER, knowledge_measurements=_NothingMeasured(),
        knowledge_queues=queues if queues is not None else _Queues(),
    )


class TestWhatAProjectThatSetNothingGets:
    def test_reviewed_with_no_second_opinion_and_the_installations_budget(self) -> None:
        """KR-6: the shipped configuration caps the review. Nothing has to be switched on for it —
        an absent key IS the default, and the mutation that reads it as None is red here."""
        reviewer = read_knowledge_reviewer({}, OFFER, Measurements())

        assert (reviewer.enabled, reviewer.second_opinion) == (True, "")
        assert reviewer.daily_budget == KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT
        assert (reviewer.budget_source, reviewer.budget_default) == (
            BUDGET_SOURCE_DEFAULT, KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
        )

    def test_the_tickets_default_is_still_no_limit(self) -> None:
        """One reader, two defaults: KR-6 changed knowledge review's and left distillation's."""
        assert read_ticket_distiller({}, OFFER).daily_budget is None

    async def test_the_page_says_so_with_the_queue(self) -> None:
        answer = await _servicer(_Settings()).get_knowledge_review_settings(
            GetKnowledgeReviewSettingsRequest(project_id=PID),
        )

        assert (answer.enabled, answer.second_opinion) == (True, "")
        assert answer.daily_budget == KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT
        assert (answer.budget_source, answer.budget_default) == (
            BUDGET_SOURCE_DEFAULT, KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
        )
        assert (answer.queue.waiting, answer.queue.spent_today) == (12, 7)
        assert answer.queue.budget_left == KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT - 7, (
            "the default is a budget like any other: what is left of it counts down"
        )
        assert answer.queue.requested == 5, "what a person asked for is on the page, apart from the budget"
        assert (answer.queue.read_waiting, answer.queue.read_window_days) == (4, 14), (
            "what agents were shown lately goes next, and the page says over how many days (KR-9)"
        )
        assert answer.queue.resets_at == "00:00 UTC"


class TestAChangeWritesOnlyWhatItNames:
    async def test_switching_off_keeps_the_model_and_the_budget(self) -> None:
        settings = _Settings({"knowledge_review": {"model": "claude-opus-5-5", "daily_budget": 40}})

        answer = await _servicer(settings).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, enabled=False),
        )

        assert settings.writes == [(PID, "knowledge_review", {
            "model": "claude-opus-5-5", "daily_budget": 40, "enabled": False,
        })]
        assert (answer.enabled, answer.model, answer.daily_budget) == (False, "claude-opus-5-5", 40)

    async def test_saving_the_model_keeps_the_switch(self) -> None:
        """The request a page sent before the switch existed names only the model: a project switched
        off must not be switched on by it."""
        settings = _Settings({"knowledge_review": {"enabled": False}})

        await _servicer(settings).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, model="claude-sonnet-5"),
        )

        assert settings.writes[-1][2] == {"enabled": False, "model": "claude-sonnet-5"}

    async def test_a_budget_of_zero_goes_back_to_the_installations_default(self) -> None:
        """An empty field means "I have no opinion", and since KR-6 that is the installation's
        number, not the absence of a limit."""
        settings = _Settings({"knowledge_review": {"daily_budget": 40}})

        answer = await _servicer(settings).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, daily_budget=0),
        )

        assert settings.writes[-1][2] == {}, "a default is not stored"
        assert answer.daily_budget == KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT
        assert answer.budget_source == BUDGET_SOURCE_DEFAULT

    async def test_what_is_left_of_the_budget_is_on_the_page(self) -> None:
        settings = _Settings()

        answer = await _servicer(settings).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, daily_budget=10),
        )

        assert (answer.daily_budget, answer.queue.spent_today, answer.queue.budget_left) == (10, 7, 3)
        assert answer.budget_source == BUDGET_SOURCE_CHOSEN


class TestNoLimitIsAChoiceOfItsOwn:
    """KR-6: "no limit" is stored, as None, and is told apart from "nobody chose"."""

    def test_with_changes_stores_a_chosen_no_limit(self) -> None:
        stored = with_changes({"daily_budget": 40}, offer=OFFER, no_limit=True)

        assert stored == {"daily_budget": None}

    def test_a_stored_none_reads_back_as_no_limit_a_person_chose(self) -> None:
        reviewer = read_knowledge_reviewer(
            {"knowledge_review": {"daily_budget": None}}, OFFER, Measurements(),
        )

        assert (reviewer.daily_budget, reviewer.budget_source) == (None, BUDGET_SOURCE_UNLIMITED)

    def test_a_number_and_no_limit_at_once_is_refused(self) -> None:
        with pytest.raises(UnusableReviewSettingsError, match="no limit"):
            with_changes({}, offer=OFFER, daily_budget=40, no_limit=True)

    async def test_the_page_saves_it_and_shows_it(self) -> None:
        settings = _Settings()

        answer = await _servicer(settings).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, no_limit=True),
        )

        assert settings.writes[-1][2] == {"daily_budget": None}
        assert (answer.daily_budget, answer.budget_source) == (None, BUDGET_SOURCE_UNLIMITED)
        assert answer.queue.budget_left is None

    async def test_asking_for_both_is_refused_before_anything_is_written(self) -> None:
        settings = _Settings()

        with pytest.raises(GRPCError) as refused:
            await _servicer(settings).set_knowledge_review_settings(
                SetKnowledgeReviewSettingsRequest(project_id=PID, daily_budget=40, no_limit=True),
            )

        assert refused.value.status is Status.INVALID_ARGUMENT
        assert settings.writes == []


class TestTheSecondOpinion:
    def test_another_family_s_model_is_stored(self) -> None:
        assert with_changes({}, offer=OFFER, second_opinion="claude-opus-5-5") == {
            "second_opinion": "claude-opus-5-5",
        }

    def test_empty_switches_it_off(self) -> None:
        assert with_changes({"second_opinion": "claude-opus-5-5"}, offer=OFFER, second_opinion="") == {}

    @pytest.mark.parametrize("second", ["claude-opus-5", "opus"])
    def test_a_model_the_installation_does_not_offer_is_refused(self, second: str) -> None:
        with pytest.raises(UnusableReviewSettingsError, match="not offered"):
            with_changes({}, offer=OFFER, second_opinion=second)

    def test_the_reviewer_s_own_model_is_no_second_opinion(self) -> None:
        with pytest.raises(UnusableReviewSettingsError, match="another family"):
            with_changes({"model": "claude-sonnet-5"}, offer=OFFER, second_opinion="claude-sonnet-5")

    def test_a_new_reviewer_of_the_second_opinion_s_family_is_refused(self) -> None:
        """The pair is judged as it will stand: changing only the reviewer can turn the second
        opinion into the reviewer asked again."""
        with pytest.raises(UnusableReviewSettingsError, match="another family"):
            with_changes({"second_opinion": "claude-opus-5-5"}, offer=OFFER, model="claude-opus-5-5")

    def test_a_new_reviewer_of_another_family_keeps_the_second_opinion(self) -> None:
        assert with_changes(
            {"second_opinion": "claude-opus-5-5"}, offer=OFFER, model="claude-sonnet-5",
        ) == {"second_opinion": "claude-opus-5-5", "model": "claude-sonnet-5"}

    async def test_a_refused_change_writes_nothing(self) -> None:
        settings = _Settings()

        with pytest.raises(GRPCError) as refused:
            await _servicer(settings).set_knowledge_review_settings(
                SetKnowledgeReviewSettingsRequest(project_id=PID, second_opinion="gpt-5"),
            )

        assert refused.value.status is Status.INVALID_ARGUMENT
        assert settings.writes == []


class TestAStoredValueNobodyCanUse:
    @pytest.mark.parametrize(("stored", "says"), [
        ({"second_opinion": "claude-opus-4"}, "claude-opus-4"),
        ({"daily_budget": 0}, "daily budget"),
        ({"enabled": "false"}, "enabled"),
    ])
    async def test_is_refused_by_name_and_shown_as_stored(self, stored: dict[str, object], says: str) -> None:
        with pytest.raises(UnusableReviewSettingsError, match=says):
            read_knowledge_reviewer({"knowledge_review": stored}, OFFER, Measurements())

        answer = await _servicer(_Settings({"knowledge_review": stored})).get_knowledge_review_settings(
            GetKnowledgeReviewSettingsRequest(project_id=PID),
        )
        assert says in answer.unusable_reason

    async def test_a_negative_budget_cannot_be_saved(self) -> None:
        settings = _Settings()

        with pytest.raises(GRPCError) as refused:
            await _servicer(settings).set_knowledge_review_settings(
                SetKnowledgeReviewSettingsRequest(project_id=PID, daily_budget=-5),
            )

        assert (refused.value.status, settings.writes) == (Status.INVALID_ARGUMENT, [])


class TestAQueueThatCouldNotBeRead:
    async def test_is_said_and_never_zero(self) -> None:
        answer = await _servicer(_Settings(), _Queues(fails=ConnectionError("graph-service is restarting"))) \
            .get_knowledge_review_settings(GetKnowledgeReviewSettingsRequest(project_id=PID))

        assert (answer.queue.waiting, answer.queue.spent_today, answer.queue.budget_left) == (None, None, None)
        assert answer.queue.requested is None
        assert answer.queue.read_waiting is None, "an unread queue says nothing was read, not that none was"
        assert "graph-service is restarting" in answer.queue.unknown_reason
        assert answer.model, "the settings themselves still answer"


class TestTheQueueIsReadOffGraphService:
    """`GraphKnowledgeQueues` carries every count of graph-service's own message — read off the
    message, so a count the queue learns to carry and this hop forgets is red here."""

    async def test_every_count_arrives(self) -> None:
        sent = KnowledgeReviewQueue(
            waiting=40, probes_waiting=3, taken_today=100, probes_today=11, paused_at="", requested=32,
            read_waiting=17, read_window_days=14, waiting_code=25, waiting_pairs=15,
            taken_today_code=60, taken_today_pairs=29,
        )

        class _Graph:
            async def get_knowledge_review_queue(self, request: GetKnowledgeReviewQueueRequest) -> KnowledgeReviewQueue:
                assert request.project_id == PID
                return sent

        queue = await GraphKnowledgeQueues(_Graph()).of(PID)  # type: ignore[arg-type]

        assert (queue.waiting, queue.probes_waiting, queue.spent_today, queue.requested) == (40, 3, 100, 32)
        assert (queue.probes_today, queue.read_waiting, queue.read_window_days) == (11, 17, 14)
        assert (queue.waiting_code, queue.waiting_pairs, queue.taken_today_code, queue.taken_today_pairs) == (
            25, 15, 60, 29,
        )
        # `paused_at` is the one count not carried: the page reads the switch from the settings.
        carried = {
            "waiting", "probes_waiting", "taken_today", "probes_today", "requested",
            "read_waiting", "read_window_days", "waiting_code", "waiting_pairs", "taken_today_code",
            "taken_today_pairs", "diagnostics",
        }
        assert set(KnowledgeReviewQueue.__dataclass_fields__) - carried == {"paused_at"}
