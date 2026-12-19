"""The installation's model list follows the host worker, with no restart in between.

The list is asked for through the channel the host worker already speaks (Temporal),
adopted by the servicer, and rendered by the settings pages that already existed. A
failed ask keeps the last list; an empty answer falls back to the built-in one (or the
explicit ``AI_COUNCIL_REVIEW_MODELS``); an operator who pinned the variable is never
second-guessed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetKnowledgeReviewSettingsRequest,
    GetReviewSettingsRequest,
)
from ai_council_shared.workflows.claude_models import ClaudeModelOption, ClaudeModels
from review_service.domain.knowledge_review_settings import KnowledgeQueue, Measurements
from review_service.domain.review_settings import ReviewerOffer, ReviewModel
from review_service.host_models import TemporalModelCatalog
from review_service.servicer import ReviewServicer

PID = "11111111-2222-3333-4444-555555555555"


class _Read:
    """The host worker's answer, or the failure the Temporal call would have raised."""

    def __init__(self, answer: ClaudeModels | BaseException) -> None:
        self._answer = answer
        self.calls = 0

    async def __call__(self) -> ClaudeModels:
        self.calls += 1
        if isinstance(self._answer, BaseException):
            raise self._answer
        return self._answer


class _Scripted:
    """A sequence of host answers, one per refresh — the second can fail the first."""

    def __init__(self, *answers: ClaudeModels | BaseException) -> None:
        self._answers = list(answers)
        self.calls = 0

    async def __call__(self) -> ClaudeModels:
        self.calls += 1
        answer = self._answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class _Settings:
    async def read(self, project_id: str) -> Mapping[str, object]:
        del project_id
        return {}

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]:
        del project_id, section, value
        return {}


class _NothingMeasured:
    async def of(self, project_id: str) -> Measurements:
        del project_id
        return Measurements()


class _Queues:
    async def of(self, project_id: str, *, include_diagnostics: bool = False) -> KnowledgeQueue:
        del project_id, include_diagnostics
        return KnowledgeQueue(waiting=0, probes_waiting=0, spent_today=0)


def _catalog(
    read: Callable[[], Awaitable[ClaudeModels]],
    *,
    fallback: ReviewerOffer | None = None,
    enabled: bool = True,
) -> TemporalModelCatalog:
    return TemporalModelCatalog(
        host="temporal:7233", namespace="ai-council", task_queue="ai-council-orchestrator",
        fallback=fallback or ReviewerOffer.built_in(), enabled=enabled, read=read,
    )


def _servicer() -> ReviewServicer:
    return ReviewServicer(
        reader=object(),  # type: ignore[arg-type]
        project_settings=_Settings(),
        offer=ReviewerOffer.built_in(),
        knowledge_measurements=_NothingMeasured(),
        knowledge_queues=_Queues(),
    )


@pytest.mark.asyncio
async def test_the_host_workers_answer_becomes_the_offer() -> None:
    catalog = _catalog(_Read(ClaudeModels(models=[
        ClaudeModelOption(id="deepseek-flash[1m]", label="deepseek-flash[1m]"),
        ClaudeModelOption(id="deepseek-flash", label="deepseek-flash"),
    ])))
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is True

    assert applied[0].ids == ("deepseek-flash[1m]", "deepseek-flash")


@pytest.mark.asyncio
async def test_a_failed_ask_keeps_the_offer_it_had() -> None:
    catalog = _catalog(_Read(RuntimeError("no host worker")))
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is False

    assert applied == []


@pytest.mark.asyncio
async def test_a_host_that_names_no_model_falls_back_to_the_built_in_list() -> None:
    fallback = ReviewerOffer.from_setting("qwen3-max=Qwen3 Max")
    catalog = _catalog(_Read(ClaudeModels(models=[])), fallback=fallback)
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is True

    assert applied == [fallback]


@pytest.mark.asyncio
async def test_an_answer_with_a_reason_is_a_failed_ask() -> None:
    """A reason is the host NOT answering — never the host answering "no models".

    The workflow carries every failure (an absent worker, an unreadable settings
    file, a size wall) as ``ClaudeModels(reason=...)``. Reading that as an empty
    catalogue would revert the offer to the built-in Claude list for the duration
    of an outage, and a project whose stored reviewer is no longer offered then has
    its own review refused — the failure one hop further along.
    """
    catalog = _catalog(_Read(ClaudeModels(models=[], reason="the settings file is not JSON")))
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is False

    assert applied == []
    assert "the settings file is not JSON" in catalog.last_failure


@pytest.mark.asyncio
async def test_a_host_that_could_not_answer_keeps_the_list_it_had() -> None:
    catalog = _catalog(_Scripted(
        ClaudeModels(models=[ClaudeModelOption(id="deepseek-flash", label="deepseek-flash")]),
        ClaudeModels(models=[], reason="no worker took read_claude_models"),
    ))
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is True
    assert await catalog.refresh_and_apply(applied.append) is False

    assert [offer.ids for offer in applied] == [("deepseek-flash",)]
    assert "no worker took read_claude_models" in catalog.last_failure


@pytest.mark.asyncio
async def test_an_explicit_list_is_never_second_guessed() -> None:
    read = _Read(ClaudeModels(models=[ClaudeModelOption(id="should-not-be-read", label="")]))
    catalog = _catalog(read, enabled=False)
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is False

    assert read.calls == 0
    assert applied == []


@pytest.mark.asyncio
async def test_a_malformed_answer_is_a_failed_ask_not_a_broken_page() -> None:
    catalog = _catalog(_Read(ClaudeModels(models=[
        ClaudeModelOption(id="not a full id", label="Broken"),
    ])))
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is False

    assert applied == []


@pytest.mark.asyncio
async def test_both_settings_pages_render_the_adopted_list() -> None:
    """The two pages the user named read the SAME offer — the one the catalog set."""
    servicer = _servicer()
    catalog = _catalog(_Read(ClaudeModels(models=[
        ClaudeModelOption(id="deepseek-flash[1m]", label="deepseek-flash[1m]"),
        ClaudeModelOption(id="deepseek-flash", label="deepseek-flash"),
    ])))

    assert await catalog.refresh_and_apply(servicer.apply_offer) is True

    code = await servicer.get_review_settings(GetReviewSettingsRequest(project_id=PID))
    knowledge = await servicer.get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id=PID),
    )
    assert [model.id for model in code.models] == ["deepseek-flash[1m]", "deepseek-flash"]
    assert [model.id for model in knowledge.models] == ["deepseek-flash[1m]", "deepseek-flash"]


@pytest.mark.asyncio
async def test_the_adopted_list_is_what_the_servicer_offers() -> None:
    servicer = _servicer()
    adopted = ReviewerOffer(models=(ReviewModel(id="deepseek-flash[1m]", label="deepseek"),))

    servicer.apply_offer(adopted)

    assert servicer.offer == adopted
