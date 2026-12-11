"""The knowledge reviewer is the project's choice, offered beside how each model measured (ADR-195,
R-KR-38, R-KR-39).

Pinned here, against the real servicer with a settings store and a measurements reader standing in
for state-service and graph-service:

1. a project that chose nothing is reviewed by the offered model with the best measured precision —
   ties to the one offered first — and by the installation's first when nothing is measured;
2. a measurement counts only for the prompt the reviewer answers with now: the reader keeps those,
   and a reviewer that does not name its prompt makes none count;
3. a stored choice nobody offers is refused by name and comes back AS STORED, never replaced;
4. a choice is written as the project's ``knowledge_review`` section, refused when not offered, and
   nothing is written when the measurements could not be read;
5. what could not be read is said as ours to fix, and a deployment without the reader as not wired.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    KnowledgeReviewCalibration,
    ListKnowledgeReviewCalibrationsRequest,
    ListKnowledgeReviewCalibrationsResponse,
)
from ai_council_proto.ai_council.review.v1 import (
    GetKnowledgeReviewSettingsRequest,
    KnowledgeReviewSettingsResponse,
    SetKnowledgeReviewSettingsRequest,
)
from grpclib import GRPCError
from grpclib.const import Status
from review_service.domain.knowledge_review_settings import (
    DEFAULT_MEASURED,
    DEFAULT_OFFERED,
    Measurement,
    Measurements,
    default_reviewer,
    ranked_models,
)
from review_service.domain.review_settings import ReviewerOffer, ReviewModel
from review_service.knowledge_measurements import GraphKnowledgeMeasurements
from review_service.project_settings import ProjectNotFoundError
from review_service.servicer import ReviewServicer

pytestmark = pytest.mark.requirement("R-KR-38")

PID = "11111111-2222-3333-4444-555555555555"
OFFER = ReviewerOffer(models=(
    ReviewModel(id="claude-sonnet-5", label="Sonnet 5"),
    ReviewModel(id="claude-opus-5-5", label="Opus 5.5"),
    ReviewModel(id="claude-haiku-4-5-20251001", label="Haiku 4.5"),
))


def _measured(precision: float | None, **fields: Any) -> Measurement:  # noqa: ANN401
    return Measurement(precision_lower=precision, probes=325, finished_at="2026-10-01T20:00:00+00:00", **fields)


class _Settings:
    def __init__(self, blob: Mapping[str, object] | None = None, *, fails: Exception | None = None) -> None:
        self.blob: dict[str, object] = dict(blob or {})
        self.fails = fails
        self.writes: list[tuple[str, str, dict[str, object]]] = []

    async def read(self, project_id: str) -> Mapping[str, object]:
        del project_id
        if self.fails is not None:
            raise self.fails
        return self.blob

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]:
        if self.fails is not None:
            raise self.fails
        self.writes.append((project_id, section, dict(value)))
        self.blob[section] = dict(value)
        return self.blob


class _Measured:
    def __init__(self, measurements: Measurements | None = None, *, fails: Exception | None = None) -> None:
        self.measurements = measurements or Measurements()
        self.fails = fails
        self.asked: list[str] = []

    async def of(self, project_id: str) -> Measurements:
        self.asked.append(project_id)
        if self.fails is not None:
            raise self.fails
        return self.measurements


def _servicer(settings: _Settings | None = None, measured: _Measured | None = None) -> ReviewServicer:
    return ReviewServicer(
        reader=object(),  # type: ignore[arg-type]
        project_settings=settings, offer=OFFER, knowledge_measurements=measured,
    )


# --- the default -------------------------------------------------------------------------------


@pytest.mark.requirement("R-KR-39")
def test_the_best_measured_model_is_the_default() -> None:
    measurements = Measurements(by_model={
        "claude-sonnet-5": _measured(0.41), "claude-opus-5-5": _measured(0.62),
        "claude-haiku-4-5-20251001": _measured(None),
    })

    assert default_reviewer(OFFER, measurements) == ("claude-opus-5-5", DEFAULT_MEASURED)


@pytest.mark.requirement("R-KR-39")
def test_a_tie_goes_to_the_model_offered_first() -> None:
    measurements = Measurements(by_model={
        "claude-opus-5-5": _measured(0.5), "claude-sonnet-5": _measured(0.5),
    })

    assert default_reviewer(OFFER, measurements) == ("claude-sonnet-5", DEFAULT_MEASURED)


@pytest.mark.requirement("R-KR-39")
def test_with_nothing_bounded_the_installation_s_first_is_the_default() -> None:
    nothing = Measurements(by_model={"claude-opus-5-5": _measured(None)})

    assert default_reviewer(OFFER, nothing) == ("claude-sonnet-5", DEFAULT_OFFERED)
    assert default_reviewer(OFFER, Measurements()) == ("claude-sonnet-5", DEFAULT_OFFERED)


def test_a_measured_model_the_installation_no_longer_offers_is_not_the_default() -> None:
    gone = Measurements(by_model={"claude-opus-5": _measured(0.99), "claude-sonnet-5": _measured(0.2)})

    assert default_reviewer(OFFER, gone) == ("claude-sonnet-5", DEFAULT_MEASURED)


# --- the measurements reader --------------------------------------------------------------------


class _Graph:
    def __init__(self, response: ListKnowledgeReviewCalibrationsResponse) -> None:
        self.response = response
        self.asked: list[ListKnowledgeReviewCalibrationsRequest] = []

    async def list_knowledge_review_calibrations(
        self, request: ListKnowledgeReviewCalibrationsRequest,
    ) -> ListKnowledgeReviewCalibrationsResponse:
        self.asked.append(request)
        return self.response


def _calibration(model: str, prompt: str, precision: float | None) -> KnowledgeReviewCalibration:
    return KnowledgeReviewCalibration(
        state="done", model=model, prompt_identity=prompt, precision_lower=precision, tpr_lower=0.7,
        fpr_upper=0.01, probes=325, finished_at="2026-10-01T20:00:00+00:00",
    )


@pytest.mark.requirement("R-KR-39")
@pytest.mark.asyncio
async def test_only_measurements_of_the_current_prompt_count() -> None:
    graph = _Graph(ListKnowledgeReviewCalibrationsResponse(
        calibrations=[
            _calibration("claude-opus-5-5", "kr-now", 0.62),
            _calibration("claude-sonnet-5", "kr-old", 0.9),
            _calibration("mixed", "kr-now", 0.99),
        ],
        live_prompt_identity="kr-now", live_model="claude-opus-5-5",
    ))

    measured = await GraphKnowledgeMeasurements(graph).of(PID)  # type: ignore[arg-type]

    assert [r.project_id for r in graph.asked] == [PID]
    assert dict(measured.by_model) == {"claude-opus-5-5": _measured(0.62), "mixed": _measured(0.99)}
    assert measured.current_prompt == "kr-now"
    # A set answered by several models is no offered model's: it never becomes the default.
    assert default_reviewer(OFFER, measured) == ("claude-opus-5-5", DEFAULT_MEASURED)


@pytest.mark.requirement("R-KR-39")
@pytest.mark.asyncio
async def test_a_reviewer_that_does_not_name_its_prompt_makes_no_measurement_count() -> None:
    graph = _Graph(ListKnowledgeReviewCalibrationsResponse(
        calibrations=[_calibration("claude-opus-5-5", "", 0.62)], live_prompt_identity="",
    ))

    measured = await GraphKnowledgeMeasurements(graph).of(PID)  # type: ignore[arg-type]

    assert dict(measured.by_model) == {}


# --- the RPCs -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_project_that_chose_nothing_is_offered_every_model_with_its_measurement() -> None:
    measured = _Measured(Measurements(
        by_model={"claude-opus-5-5": _measured(0.62)}, current_prompt="kr-now",
    ))

    answer = await _servicer(_Settings(), measured).get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )

    assert (answer.model, answer.chosen, answer.default_because) == (
        "claude-opus-5-5", False, DEFAULT_MEASURED,
    )
    assert [(m.id, m.is_default, m.measured) for m in answer.models] == [
        ("claude-sonnet-5", False, False), ("claude-opus-5-5", True, True),
        ("claude-haiku-4-5-20251001", False, False),
    ]
    opus = answer.models[1]
    assert (opus.probes, opus.measured_at) == (325, "2026-10-01T20:00:00+00:00")
    sonnet = answer.models[0]
    assert (sonnet.probes, sonnet.measured_at, sonnet.second_opinion_needed) == (0, "", None), (
        "not measured is not a verdict"
    )
    assert (answer.current_prompt_identity, answer.unusable_reason, answer.default_among) == ("kr-now", "", 1)


@pytest.mark.requirement("R-KR-39")
def test_the_default_says_how_many_models_it_was_chosen_among() -> None:
    """KR-33: «the best of N» and «the only one measured» are the server's to say. A model measured with
    nothing to bound ranks nothing, and a set answered by several models is no offered model's."""
    one = Measurements(by_model={
        "claude-opus-5-5": _measured(0.62), "claude-sonnet-5": _measured(None), "mixed": _measured(0.99),
    })
    two = Measurements(by_model={"claude-opus-5-5": _measured(0.62), "claude-haiku-4-5-20251001": _measured(0.7)})

    assert ranked_models(OFFER, one) == ("claude-opus-5-5",)
    assert ranked_models(OFFER, two) == ("claude-haiku-4-5-20251001", "claude-opus-5-5")
    assert ranked_models(OFFER, Measurements()) == ()
    assert default_reviewer(OFFER, two) == ("claude-haiku-4-5-20251001", DEFAULT_MEASURED), (
        "the default is the first of the ranking it is said to be chosen among"
    )


@pytest.mark.requirement("R-KR-39")
@pytest.mark.asyncio
async def test_the_settings_count_only_the_models_the_default_was_ranked_among() -> None:
    """The answer's `default_among` is the ranking's, not the number of measurements: a model measured
    with nothing to bound and a set answered by several models stand beside the one that ranks."""
    measured = _Measured(Measurements(by_model={
        "claude-opus-5-5": _measured(0.62), "claude-sonnet-5": _measured(None), "mixed": _measured(0.99),
    }, current_prompt="kr-now"))

    answer = await _servicer(_Settings(), measured).get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )

    assert (answer.model, answer.default_because, answer.default_among) == ("claude-opus-5-5", DEFAULT_MEASURED, 1)
    assert sum(m.measured for m in answer.models) == 2, "the control: two offered models were measured"


@pytest.mark.requirement("R-KR-51")
@pytest.mark.asyncio
async def test_each_model_carries_the_second_opinion_verdict_of_its_own_measurement() -> None:
    """KR-33: the verdict is graph-service's, read off the row the default is ranked by — never
    decided here. A verdict review-service computed from the counts would say «needed» for opus."""
    measured = _Measured(Measurements(by_model={
        "claude-opus-5-5": _measured(
            0.62, second_opinion_needed=None, code_task_not_judged="the control was not measured",
            fixture_holds=40, fixture_wrong=3, fixture_outdated=9, fixture_outdated_marked=9,
            fixture_control=None,
        ),
        "claude-sonnet-5": _measured(
            0.4, second_opinion_needed=False, fixture_holds=41, fixture_wrong=0, fixture_outdated=24,
            fixture_outdated_marked=24, fixture_control=True,
        ),
    }, current_prompt="kr-now"))

    answer = await _servicer(_Settings(), measured).get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )

    by_id = {m.id: m for m in answer.models}
    opus, sonnet = by_id["claude-opus-5-5"], by_id["claude-sonnet-5"]
    assert (opus.second_opinion_needed, opus.code_task_not_judged, opus.fixture_wrong, opus.fixture_holds) == (
        None, "the control was not measured", 3, 40,
    )
    assert (sonnet.second_opinion_needed, sonnet.fixture_control, sonnet.fixture_outdated_marked) == (False, True, 24)
    assert (answer.model, answer.default_among) == ("claude-opus-5-5", 2)


def test_no_floor_crosses_the_settings_since_marks_apply_on_their_own() -> None:
    """KC-2.19: no precision gates a mark, so neither answer carries a floor a page could show as a
    rule — the field is retired on the wire, not left at a number nobody reads."""
    assert "precision_floor" not in {f.name for f in dataclasses.fields(Measurements)}
    assert "precision_floor" not in KnowledgeReviewSettingsResponse().to_dict(include_default_values=True)
    assert "precision_floor" not in ListKnowledgeReviewCalibrationsResponse().to_dict(
        include_default_values=True,
    )


@pytest.mark.asyncio
async def test_a_chosen_model_is_the_reviewer_whatever_measured_better() -> None:
    measured = _Measured(Measurements(by_model={"claude-opus-5-5": _measured(0.62)}))
    settings = _Settings({"knowledge_review": {"model": "claude-haiku-4-5-20251001"}})

    answer = await _servicer(settings, measured).get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )

    assert (answer.model, answer.chosen) == ("claude-haiku-4-5-20251001", True)


@pytest.mark.asyncio
async def test_a_stored_choice_nobody_offers_comes_back_as_stored_with_the_reason() -> None:
    settings = _Settings({"knowledge_review": {"model": "claude-opus-5"}})

    answer = await _servicer(settings, _Measured()).get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )

    assert (answer.model, answer.chosen) == ("claude-opus-5", True)
    assert "'claude-opus-5' is not offered" in answer.unusable_reason
    assert "waits until it is changed" in answer.unusable_reason


@pytest.mark.asyncio
async def test_the_code_review_choice_is_not_the_knowledge_reviewer() -> None:
    settings = _Settings({"review": {"model": "claude-opus-5-5", "language": "en"}})

    answer = await _servicer(settings, _Measured()).get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )

    assert (answer.model, answer.chosen, answer.default_because) == (
        "claude-sonnet-5", False, DEFAULT_OFFERED,
    )


@pytest.mark.asyncio
async def test_a_choice_is_written_as_the_project_s_knowledge_review_section() -> None:
    settings = _Settings({"review": {"model": "claude-sonnet-5", "language": "ru"}})

    answer = await _servicer(settings, _Measured()).set_knowledge_review_settings(
        SetKnowledgeReviewSettingsRequest(project_id=PID, model="claude-opus-5-5"),
    )

    assert settings.writes == [(PID, "knowledge_review", {"model": "claude-opus-5-5"})]
    assert settings.blob["review"] == {"model": "claude-sonnet-5", "language": "ru"}
    assert (answer.model, answer.chosen) == ("claude-opus-5-5", True)


@pytest.mark.asyncio
async def test_a_model_the_installation_does_not_offer_cannot_be_saved() -> None:
    settings = _Settings()

    with pytest.raises(GRPCError) as refused:
        await _servicer(settings, _Measured()).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, model="claude-opus-5"),
        )

    assert refused.value.status is Status.INVALID_ARGUMENT
    assert "claude-opus-5" in str(refused.value.message)
    assert settings.writes == []


@pytest.mark.asyncio
async def test_nothing_is_written_when_the_measurements_could_not_be_read() -> None:
    settings = _Settings()
    measured = _Measured(fails=ConnectionRefusedError("graph-service is restarting"))

    with pytest.raises(GRPCError) as refused:
        await _servicer(settings, measured).set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(project_id=PID, model="claude-opus-5-5"),
        )

    assert refused.value.status is Status.UNAVAILABLE
    assert "graph-service is restarting" in str(refused.value.message)
    assert settings.writes == []


@pytest.mark.asyncio
async def test_measurements_that_could_not_be_read_are_said_not_guessed() -> None:
    measured = _Measured(fails=ConnectionRefusedError("graph-service is restarting"))

    with pytest.raises(GRPCError) as refused:
        await _servicer(_Settings(), measured).get_knowledge_review_settings(
            GetKnowledgeReviewSettingsRequest(project_id=PID),
        )

    assert refused.value.status is Status.UNAVAILABLE
    assert "how this project's knowledge reviewers measured could not be read" in str(
        refused.value.message,
    )


@pytest.mark.asyncio
async def test_an_unknown_project_is_the_caller_s_to_fix() -> None:
    unknown = _servicer(_Settings(fails=ProjectNotFoundError("no such project")), _Measured())

    with pytest.raises(GRPCError) as refused:
        await unknown.get_knowledge_review_settings(GetKnowledgeReviewSettingsRequest(project_id=PID))

    assert refused.value.status is Status.NOT_FOUND


@pytest.mark.asyncio
async def test_a_deployment_without_the_measurements_reader_says_it_is_not_wired() -> None:
    with pytest.raises(GRPCError) as refused:
        await _servicer(_Settings(), None).get_knowledge_review_settings(
            GetKnowledgeReviewSettingsRequest(project_id=PID),
        )

    assert refused.value.status is Status.FAILED_PRECONDITION
    assert "measurements reader" in str(refused.value.message)
