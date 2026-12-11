"""The AI chat's model choice: the offer, the stored value, and every refusal.

The rules mirror the reviewer's setting (ADR-165/166, ADR-207): the first offered
model is the default, defaults are not written, and a stored value the installation
does not offer is REFUSED — never silently replaced.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.host_claude import BUILT_IN_CLAUDE_MODELS, HostClaudeSettings
from claude_bridge.chat_models import (
    SETTINGS_SECTION,
    ChatModelOffer,
    ChatModelsSettingError,
    UnusableChatModelError,
    as_section,
    checked,
    read_chat_settings,
)


def _host(*models: str, problem: str = "") -> HostClaudeSettings:
    env: dict[str, str] = {}
    keys = (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "CLAUDE_CODE_SUBAGENT_MODEL",
    )
    for key, model in zip(keys, models, strict=False):
        env[key] = model
    return HostClaudeSettings(path=Path("/etc/claude/settings.json"), env=env, problem=problem)


class TestTheOffer:
    def test_the_list_is_what_the_host_names_in_order(self) -> None:
        offer = ChatModelOffer.from_host(
            _host("deepseek-flash[1m]", "deepseek-flash"),
        )
        assert offer.ids == ("deepseek-flash[1m]", "deepseek-flash")
        assert offer.default == "deepseek-flash[1m]"
        assert offer.source == "/etc/claude/settings.json"

    def test_a_host_that_names_nothing_gets_the_built_in_list_and_says_why(self) -> None:
        offer = ChatModelOffer.from_host(_host())
        assert offer.ids == tuple(model_id for model_id, _label in BUILT_IN_CLAUDE_MODELS)
        assert "names no model" in offer.source
        assert "/etc/claude/settings.json" in offer.source

    def test_a_host_file_that_could_not_be_read_is_not_reported_as_an_empty_one(self) -> None:
        offer = ChatModelOffer.from_host(_host(problem="PermissionError: denied"))
        assert offer.ids == tuple(model_id for model_id, _label in BUILT_IN_CLAUDE_MODELS)
        assert "PermissionError: denied" in offer.source

    def test_an_id_with_whitespace_is_refused_naming_the_file(self) -> None:
        with pytest.raises(ChatModelsSettingError) as exc:
            ChatModelOffer.from_host(_host("deepseek flash"))
        assert "/etc/claude/settings.json" in str(exc.value)
        assert "whitespace" in str(exc.value)

    def test_the_same_model_twice_is_refused(self) -> None:
        with pytest.raises(ChatModelsSettingError) as exc:
            ChatModelOffer.from_ids(["model-a", "model-a"], source="the list")
        assert "twice" in str(exc.value)

    def test_the_built_in_list_is_the_one_the_reviewer_offers_too(self) -> None:
        # One list in `ai_council_shared.host_claude`: two copies would drift and
        # the two screens would offer different models for the same installation.
        from review_service.domain.review_settings import BUILT_IN_REVIEW_MODELS

        assert [(m.id, m.label) for m in BUILT_IN_REVIEW_MODELS] == list(
            BUILT_IN_CLAUDE_MODELS,
        )


class TestTheProjectsChoice:
    def _offer(self) -> ChatModelOffer:
        return ChatModelOffer.from_ids(["model-a", "model-b"], source="the host")

    def test_a_project_that_chose_something_runs_it(self) -> None:
        settings = read_chat_settings({SETTINGS_SECTION: {"model": "model-b"}}, self._offer())
        assert settings.model == "model-b"

    def test_a_project_that_chose_nothing_runs_the_default(self) -> None:
        assert read_chat_settings({}, self._offer()).model == "model-a"
        assert (
            read_chat_settings({SETTINGS_SECTION: {}}, self._offer()).model == "model-a"
        )

    def test_a_choice_this_installation_no_longer_offers_is_refused(self) -> None:
        with pytest.raises(UnusableChatModelError) as exc:
            read_chat_settings({SETTINGS_SECTION: {"model": "sonnet"}}, self._offer())
        assert "not offered" in str(exc.value)
        assert "Settings > AI chat" in str(exc.value)
        assert "model-a, model-b" in str(exc.value)

    def test_a_section_that_is_not_an_object_is_refused(self) -> None:
        with pytest.raises(UnusableChatModelError):
            read_chat_settings({SETTINGS_SECTION: "model-a"}, self._offer())

    def test_what_is_written_reads_back_as_itself(self) -> None:
        offer = self._offer()
        section = as_section(checked(model="model-b", offer=offer))
        assert read_chat_settings({SETTINGS_SECTION: section}, offer).model == "model-b"
