"""The settings page says what graph-service decided about R-KR-51, and no number nobody can act on (KR-33).

The one knob of Settings → Knowledge review with a measured answer is the second opinion: R-KR-51 —
more than five wrong marks per hundred statements the code proves — is decided by graph-service on the
project's own measurement, and panel 07 shows that decision. The page beside the knob must show the SAME
decision, taken from the same measurement the default reviewer was ranked by, never recomputed: a second
copy of the rule would agree with the first until the day the rule changes.

So the road is driven whole, with the real code of every hop: graph-service's `CalibrationStanding`, its
`_calibration_message`, the wire, review-service's `measurements_from` and `_knowledge_settings_to_proto`,
the wire again, the gateway's mapper. The population is read off review-service's `Measurement` — whatever
it grows — and every field of it arrives on the page with the value the measurement holds; what stays
behind is a decision, written down below with its reason.

The precision bound is that decision: the page has no choice it informs (the system ranks the models
itself), so it does not cross the gateway any more.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import ListKnowledgeReviewCalibrationsResponse
from ai_council_proto.ai_council.review.v1 import KnowledgeReviewModelOption, KnowledgeReviewSettingsResponse
from api_gateway.routes.review import _knowledge_review_settings
from graph_service.claim_review_rpcs import _calibration_message
from graph_service.domain.claim_review_queue import CODE_HOLDS_DERIVED_FROM_CODE, CalibrationStanding
from review_service.domain.knowledge_review_settings import KnowledgeQueue, Measurement
from review_service.domain.review_settings import ReviewerOffer, ReviewModel
from review_service.knowledge_measurements import measurements_from
from review_service.servicer import _knowledge_settings_to_proto

PROMPT = "kr-now"
SONNET, OPUS, HAIKU = "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"
OFFER = ReviewerOffer(models=(
    ReviewModel(id=SONNET, label="Sonnet 5.5"),
    ReviewModel(id=OPUS, label="Opus 5.5"),
    ReviewModel(id=HAIKU, label="Haiku 5.5"),
))

#: What review-service holds and the page does not get, with the reason: an undocumented omission is
#: indistinguishable from an oversight.
STAYS_BEHIND = {
    "precision_lower": (
        "the bound `default_reviewer` ranks the models by; the page has no decision it informs, and the "
        "shares and bounds of a measurement are panel 07's (KR-33)"
    ),
}
#: The field the settings contract has its own word for.
PAGE_NAME = {"finished_at": "measured_at"}
#: The numbers that left the page with KR-33 and must not come back by another hop.
NO_LONGER_SHOWN = ("precision_lower", "tpr_lower", "fpr_upper")


def _standing(
    model: str, *, precision: float, holds: int, wrong: int, disproved: int, disproved_marked: int,
    probes: int, finished_at: str,
) -> CalibrationStanding:
    """A finished fixture set of one reviewer, as graph-service scores it."""
    return CalibrationStanding(
        state="done", model=model, prompt_identity=PROMPT, precision_lower=precision, tpr_lower=0.5,
        fpr_upper=0.15, probes=probes, finished_at=finished_at, code_holds_drawn=CODE_HOLDS_DERIVED_FROM_CODE,
        fixture_holds=holds, fixture_wrong=wrong, fixture_outdated=disproved,
        fixture_outdated_marked=disproved_marked, drawn_fixtures=holds + disproved,
    )


#: 3 wrong of 40 — 7.5 per hundred — with the control holding (18 of 19 disproved ones marked): needed.
JUDGED = _standing(
    SONNET, precision=0.0655, holds=40, wrong=3, disproved=19, disproved_marked=18, probes=366,
    finished_at="2026-11-03T11:20:17+00:00",
)
#: The same share with the control failing (5 of 19): graph-service judges nothing, and says why.
NOT_JUDGED = _standing(
    SONNET, precision=0.0655, holds=40, wrong=3, disproved=19, disproved_marked=5, probes=366,
    finished_at="2026-11-03T11:20:17+00:00",
)


def _page(*standings: CalibrationStanding) -> dict[str, Any]:
    """The settings answer the page reads, every hop the real code and both wires encoded and decoded."""
    calibrations = [message for message in (_calibration_message(s) for s in standings) if message is not None]
    graph_wire = ListKnowledgeReviewCalibrationsResponse(
        calibrations=calibrations, live_prompt_identity=PROMPT, live_model=standings[0].model,
    )
    measurements = measurements_from(ListKnowledgeReviewCalibrationsResponse().parse(bytes(graph_wire)))
    answer = _knowledge_settings_to_proto(
        {}, OFFER, measurements, KnowledgeQueue(waiting=0, probes_waiting=0, spent_today=0),
    )
    return _knowledge_review_settings(KnowledgeReviewSettingsResponse().parse(bytes(answer))).model_dump()


def _option(page: dict[str, Any], model: str) -> dict[str, Any]:
    return next(option for option in page["models"] if option["id"] == model)


class TestTheVerdictIsTheMeasurementsOwn:
    @pytest.mark.parametrize("standing", [JUDGED, NOT_JUDGED], ids=["judged", "not-judged"])
    def test_every_field_of_the_measurement_arrives_with_its_value(self, standing: CalibrationStanding) -> None:
        option = _option(_page(standing), SONNET)

        for field in dataclasses.fields(Measurement):
            if field.name in STAYS_BEHIND:
                continue
            name = PAGE_NAME.get(field.name, field.name)
            assert name in option, f"{field.name} of the measurement has no field on the page"
            assert option[name] == getattr(standing, field.name), f"{field.name} did not arrive as {name}"

    def test_the_control_of_the_two_scenarios_differs(self) -> None:
        """Without this the parametrised test above could pass on two identical verdicts."""
        assert (JUDGED.second_opinion_needed, JUDGED.code_task_not_judged) == (True, "")
        assert NOT_JUDGED.second_opinion_needed is None and NOT_JUDGED.code_task_not_judged

    def test_a_share_graph_service_did_not_judge_stays_unjudged_on_the_page(self) -> None:
        """7.5 wrong marks per hundred is past R-KR-51's five, so a rule recomputed from the counts would
        say «needed». The control failed, so graph-service said nothing — and neither may the page."""
        option = _option(_page(NOT_JUDGED), SONNET)

        assert option["fixture_wrong"] * 100 / option["fixture_holds"] > 5, "the input a second rule would misread"
        assert option["second_opinion_needed"] is None
        assert option["code_task_not_judged"] == NOT_JUDGED.code_task_not_judged
        assert option["fixture_control"] is False

    def test_each_model_carries_its_own_measurement_s_verdict(self) -> None:
        """The default is ranked by the bound, the verdict read off the same row: a swap shows here."""
        opus = _standing(
            OPUS, precision=0.2, holds=41, wrong=0, disproved=24, disproved_marked=24, probes=371,
            finished_at="2026-10-16T10:22:18+00:00",
        )

        page = _page(JUDGED, opus)

        assert (page["model"], page["default_because"], page["default_among"]) == (OPUS, "measured", 2)
        assert (_option(page, OPUS)["second_opinion_needed"], _option(page, OPUS)["fixture_holds"]) == (False, 41)
        assert (_option(page, SONNET)["second_opinion_needed"], _option(page, SONNET)["fixture_holds"]) == (True, 40)
        haiku = _option(page, HAIKU)
        assert (haiku["measured"], haiku["second_opinion_needed"], haiku["fixture_control"]) == (False, None, None)


class TestNoNumberWithoutADecision:
    def test_the_precision_bounds_do_not_reach_the_page(self) -> None:
        page = _page(JUDGED)

        for option in page["models"]:
            assert not set(NO_LONGER_SHOWN) & set(option), f"{option['id']} still carries a precision bound"

    def test_what_stays_behind_is_still_review_service_s(self) -> None:
        names = {field.name for field in dataclasses.fields(Measurement)}
        assert set(STAYS_BEHIND) <= names and set(PAGE_NAME) <= names, "a stale reason explains nothing"

    def test_a_server_older_than_the_verdict_reads_as_not_measured(self) -> None:
        """A review-service that does not send the verdict must not read as «a second opinion is not
        needed»: the verdict is optional on the wire, and absence stays absence on the page."""
        older = bytes(KnowledgeReviewSettingsResponse(
            model=SONNET, models=[KnowledgeReviewModelOption(id=SONNET, label="Sonnet 5.5", measured=True, probes=366)],
            default_because="measured", enabled=True, budget_source="default",
        ))

        page = _knowledge_review_settings(KnowledgeReviewSettingsResponse().parse(older)).model_dump()

        sonnet = _option(page, SONNET)
        assert (sonnet["measured"], sonnet["probes"]) == (True, 366), "the control: the rest still arrives"
        assert (sonnet["second_opinion_needed"], sonnet["fixture_control"]) == (None, None)
