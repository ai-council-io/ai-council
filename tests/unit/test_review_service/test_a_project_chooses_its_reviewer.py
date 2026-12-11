"""A project chooses which model reviews its changes, and in which language (ADR-165),
from the models its INSTALLATION offers (ADR-166).

The choice lives in the project's settings, section ``review``, and review-service is
the one reader of it. Until ADR-165 four callers each sent one constant — the review
screen, the MR sweep and two MCP tools — so "who reviewed this" had four places to
drift from, and the owner had none to change it.

What is on offer is the installation's: an installation whose ``claude`` CLI talks to
its own model gateway (Qwen through LiteLLM, say) runs models no built-in list names,
and a list of Claude ids there offers nothing the gateway can run. So the offer comes
from ``AI_COUNCIL_REVIEW_MODELS``, its FIRST model is the default, and an installation
that names none keeps the built-in Claude list.

What a reader of these settings must never do is SUBSTITUTE: a stored value nobody
offers any more is refused by name, because reviewing with the default instead would
sign the project's findings with a reviewer the project did not choose.
"""

from __future__ import annotations

import re

import pytest
from ai_council_shared.agent_job_contract import DEFAULT_REVIEW_LANGUAGE, REVIEW_LANGUAGES
from review_service.domain.review_settings import (
    BUILT_IN_REVIEW_MODELS,
    REVIEW_MODELS_SETTING,
    SETTINGS_SECTION,
    ReviewerOffer,
    ReviewModel,
    ReviewModelsSettingError,
    ReviewSettings,
    UnusableReviewSettingsError,
    as_section,
    checked,
    read_review_settings,
)

_BUILT_IN = ReviewerOffer.built_in()
_OFFERED = [model.id for model in BUILT_IN_REVIEW_MODELS]
#: An installation whose CLI talks to its own gateway and offers what that gateway runs.
_GATEWAY = ReviewerOffer.from_setting("qwen3-coder-plus=Qwen3 Coder Plus, qwen3-max")


class TestAProjectThatChoseNothing:
    def test_is_reviewed_by_sonnet_in_english_on_the_built_in_offer(self) -> None:
        """The owner's decision, 2026-09-24: Sonnet unless the project says otherwise.

        WHICH Sonnet is the CLI's answer, not this test's: the built-in list is held to
        the latest one by ``test_the_built_in_models_keep_up_with_the_cli.py``. A literal
        here is what kept the default at Sonnet 5 after Sonnet 5.5 shipped.
        """
        assert _BUILT_IN.default == _OFFERED[0]
        assert _BUILT_IN.default.startswith("claude-sonnet-")
        assert read_review_settings({}, _BUILT_IN) == ReviewSettings(
            model=_BUILT_IN.default, language="en",
        )

    def test_is_reviewed_by_the_first_model_its_installation_offers(self) -> None:
        assert read_review_settings({}, _GATEWAY) == ReviewSettings(
            model="qwen3-coder-plus", language="en",
        )

    def test_a_section_naming_only_a_language_keeps_the_default_model(self) -> None:
        settings = read_review_settings({SETTINGS_SECTION: {"language": "ru"}}, _GATEWAY)

        assert settings == ReviewSettings(model="qwen3-coder-plus", language="ru")

    def test_other_sections_are_not_read(self) -> None:
        """The blob is shared by every feature (ADR-035); only ``review`` is ours."""
        blob = {"precommit": {"lint_command": "ruff"}, "model": "claude-opus-5"}

        assert read_review_settings(blob, _BUILT_IN) == ReviewSettings(model=_BUILT_IN.default)


class TestAProjectThatChose:
    @pytest.mark.parametrize("model", _OFFERED)
    @pytest.mark.parametrize("language", sorted(REVIEW_LANGUAGES))
    def test_gets_exactly_what_it_chose(self, model: str, language: str) -> None:
        stored = {SETTINGS_SECTION: {"model": model, "language": language}}

        assert read_review_settings(stored, _BUILT_IN) == ReviewSettings(
            model=model, language=language,
        )

    def test_a_model_of_its_own_gateway_is_a_choice_like_any_other(self) -> None:
        stored = {SETTINGS_SECTION: {"model": "qwen3-max", "language": "ru"}}

        assert read_review_settings(stored, _GATEWAY) == ReviewSettings(
            model="qwen3-max", language="ru",
        )

    def test_what_is_written_reads_back_as_itself(self) -> None:
        chosen = ReviewSettings(model="claude-opus-5-5", language="de")

        assert read_review_settings({SETTINGS_SECTION: as_section(chosen)}, _BUILT_IN) == chosen


class TestAChoiceNobodyOffersIsRefusedNotReplaced:
    @pytest.mark.parametrize(
        ("section", "named"),
        [
            ({"model": "claude-opus-4"}, "claude-opus-4"),
            ({"model": "opus"}, "opus"),
            ({"model": ""}, "''"),
            ({"model": 5}, "5"),
            ({"language": "xx"}, "xx"),
            ({"language": "Russian"}, "Russian"),
            ({"language": None}, "None"),
        ],
    )
    def test_the_refusal_names_the_value(self, section: dict, named: str) -> None:
        with pytest.raises(UnusableReviewSettingsError) as raised:
            read_review_settings({SETTINGS_SECTION: section}, _BUILT_IN)

        assert named in str(raised.value)

    def test_a_claude_choice_on_an_installation_that_offers_qwen_is_refused(self) -> None:
        """The project chose before the installation moved to its own gateway. Reviewing
        with Qwen under that choice would sign Qwen's findings as Opus's."""
        stored = {SETTINGS_SECTION: {"model": "claude-opus-5", "language": "en"}}

        with pytest.raises(UnusableReviewSettingsError) as raised:
            read_review_settings(stored, _GATEWAY)

        assert "claude-opus-5" in str(raised.value)
        assert "qwen3-coder-plus" in str(raised.value), "the refusal must name what IS offered"

    def test_a_section_that_is_not_an_object_is_refused(self) -> None:
        with pytest.raises(UnusableReviewSettingsError, match="review settings"):
            read_review_settings({SETTINGS_SECTION: "claude-opus-5"}, _BUILT_IN)

    def test_a_chosen_value_is_checked_by_the_same_rule(self) -> None:
        """One rule for what may be stored and what may be read — two would drift."""
        with pytest.raises(UnusableReviewSettingsError):
            checked(model="claude-opus-4", language="en", offer=_BUILT_IN)
        with pytest.raises(UnusableReviewSettingsError):
            checked(model="claude-opus-5", language="en", offer=_GATEWAY)
        assert checked(model="claude-opus-5", language="ru", offer=_BUILT_IN) == ReviewSettings(
            model="claude-opus-5", language="ru",
        )


class TestTheInstallationNamesWhatItOffers:
    """``AI_COUNCIL_REVIEW_MODELS``: ``id=Label`` pairs, comma-separated, first is default."""

    @pytest.mark.parametrize("text", ["", "   ", "\n"])
    def test_naming_nothing_keeps_the_built_in_list(self, text: str) -> None:
        assert ReviewerOffer.from_setting(text) == _BUILT_IN

    def test_the_models_come_in_the_order_written_and_the_first_is_the_default(self) -> None:
        offer = ReviewerOffer.from_setting(" qwen3-coder-plus = Qwen3 Coder Plus ,qwen3-max ")

        assert offer.models == (
            ReviewModel(id="qwen3-coder-plus", label="Qwen3 Coder Plus"),
            ReviewModel(id="qwen3-max", label="qwen3-max"),
        )
        assert offer.default == "qwen3-coder-plus"
        assert offer.ids == ("qwen3-coder-plus", "qwen3-max")

    def test_a_label_may_carry_an_equals_sign(self) -> None:
        """Only the FIRST `=` separates: an id cannot contain one, a label may."""
        offer = ReviewerOffer.from_setting("m1=Fast = cheap")

        assert offer.models == (ReviewModel(id="m1", label="Fast = cheap"),)

    @pytest.mark.parametrize(
        ("text", "named"),
        [
            ("qwen3-max,,qwen3-coder-plus", "empty entry"),
            ("qwen3-max,", "empty entry"),
            ("=Qwen3 Max", "no model id"),
            ("qwen 3 max", "'qwen 3 max'"),
            ("qwen3-max,qwen3-max=Again", "'qwen3-max'"),
        ],
    )
    def test_a_list_that_cannot_be_read_is_refused_naming_the_variable(
        self, text: str, named: str,
    ) -> None:
        """The service does not start on it: an installation that asked for Qwen and
        silently got Claude would fail every review at the gateway, far from here."""
        with pytest.raises(ReviewModelsSettingError) as raised:
            ReviewerOffer.from_setting(text)

        assert REVIEW_MODELS_SETTING in str(raised.value)
        assert named in str(raised.value)

    def test_the_variable_is_the_one_the_service_reads(self) -> None:
        from review_service.config import Settings

        assert REVIEW_MODELS_SETTING == "AI_COUNCIL_REVIEW_MODELS"
        assert "review_models" in Settings.model_fields


class TestTheBuiltInModels:
    def test_the_default_is_offered(self) -> None:
        assert _BUILT_IN.default in _OFFERED
        assert DEFAULT_REVIEW_LANGUAGE in REVIEW_LANGUAGES

    def test_each_is_offered_once(self) -> None:
        assert len(set(_OFFERED)) == len(_OFFERED)

    @pytest.mark.parametrize("model", _OFFERED)
    def test_each_names_a_version_never_an_alias(self, model: str) -> None:
        """The id enters every verdict's fingerprint. An alias (``sonnet``) is "the
        latest of that family" — a moving pointer that would make a verdict taken in
        September and one taken in December compare equal."""
        assert re.search(r"\d", model), f"{model!r} names no version"

    @pytest.mark.parametrize("model", BUILT_IN_REVIEW_MODELS)
    def test_each_has_a_label_a_person_reads(self, model: ReviewModel) -> None:
        assert model.label.strip()
