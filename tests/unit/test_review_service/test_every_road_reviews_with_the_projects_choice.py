"""Every review road reviews with the model and the language the PROJECT chose (ADR-165).

Until ADR-165 the request named the model, and four callers sent one constant each.
Now no request names a reviewer: review-service reads the project's settings at the
start of every run and signs the verdicts with what it finds there. Four things follow,
each asserted on every road that starts a review:

1. the groups the host worker judges carry the project's model AND language — the
   worker runs ``claude --model`` with one and writes in the other;
2. a project that chose nothing is reviewed by the default — the first model its
   INSTALLATION offers (ADR-166; Sonnet on the built-in list), in English;
3. a stored choice nobody offers any more is REFUSED by name, never replaced by the
   default — replacing it would sign the project's findings with a reviewer it did
   not choose; a store that could not be read is refused as ours, and a deployment
   without the reader as not wired;
4. the run id folds the choice in, so asking again after the choice changed starts a
   run under the new reviewer instead of re-attaching to the old one.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewSettingsRequest,
    ReviewNotStarted,
    ReviewRunHandle,
    SetReviewSettingsRequest,
)
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDINGS_KEY,
    REVIEW_LANGUAGES,
    review_instruction,
)
from grpclib import GRPCError
from grpclib.const import Status
from review_service.domain.review_settings import (
    BUILT_IN_REVIEW_MODELS,
    ReviewerOffer,
    ReviewSettings,
)
from review_service.domain.run import GroupJudgement
from review_service.project_settings import ProjectNotFoundError
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from .test_each_review_road_decides_once_whether_its_hunks_travel import (
    _DRIVERS,
    _Measurer,
    _Reader,
    _Results,
    _Rules,
    _Writer,
)

_ROADS = ("run_review", "review_branch", "review_supplied_diff")
_CHOSEN = {"review": {"model": "claude-opus-5-5", "language": "ru"}}


class _Settings:
    """A project settings store holding one blob, or failing the way it is told to."""

    def __init__(
        self, blob: Mapping[str, object] | None = None, *, fails: Exception | None = None,
    ) -> None:
        self.blob: dict[str, object] = dict(blob or {})
        self.fails = fails
        self.writes: list[tuple[str, str, dict[str, object]]] = []

    async def read(self, project_id: str) -> Mapping[str, object]:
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


class _Recorded:
    """What the judge was handed, and which runners were built for which reviewer."""

    def __init__(self) -> None:
        self.groups: list[Any] = []
        self.runners: list[ReviewSettings] = []
        #: The project each dispatch said its groups' rules belong to (ADR-169).
        self.rules_projects: list[str] = []


#: An installation whose CLI talks to its own model gateway (ADR-166).
_GATEWAY = ReviewerOffer.from_setting("qwen3-coder-plus=Qwen3 Coder Plus,qwen3-max=Qwen3 Max")


def _servicer(
    settings: _Settings | None, recorded: _Recorded, *, offer: ReviewerOffer | None = None,
) -> ReviewServicer:
    async def judge(
        groups: Sequence[Any], *, address: Any, rules_project_id: str,  # noqa: ANN401
    ) -> list[GroupJudgement]:
        recorded.groups.extend(groups)
        recorded.rules_projects.append(rules_project_id)
        return [GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})) for _ in groups]

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        recorded.runners.append(settings)
        return ReviewRunner(
            rules=cast(Any, _Rules()), results=cast(Any, _Results()),
            writer=cast(Any, _Writer()), judge=judge,
            model=settings.model, language=settings.language,
        )

    return ReviewServicer(
        reader=cast(Any, _Reader()),
        make_runner=make_runner,
        measurer=cast(Any, _Measurer()),
        project_settings=settings,
        # None is the built-in list — what an installation that names none offers.
        offer=offer,
    )


async def _drive(road: str, servicer: ReviewServicer) -> ReviewRunHandle:
    answer = await _DRIVERS[road](servicer)
    assert isinstance(answer, ReviewRunHandle)
    if answer.run_id:
        await servicer.wait_for_run(answer.run_id)
    return answer


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_the_worker_is_handed_the_projects_model_and_language(road: str) -> None:
    recorded = _Recorded()

    answer = await _drive(road, _servicer(_Settings(_CHOSEN), recorded))

    assert answer.run_id, f"{road} started no review: {answer.unavailable_reason}"
    assert recorded.groups, f"{road} judged nothing, so this proves nothing"
    assert {(g.model, g.language) for g in recorded.groups} == {("claude-opus-5-5", "ru")}
    assert recorded.runners == [ReviewSettings(model="claude-opus-5-5", language="ru")]
    # The groups NAME their rules (contract v10); the names are read from the rules of the
    # project the review is for, and every road must say which one that is.
    assert set(recorded.rules_projects) == {"pid"}, recorded.rules_projects


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_a_project_that_chose_nothing_is_reviewed_by_the_default(road: str) -> None:
    recorded = _Recorded()

    await _drive(road, _servicer(_Settings({}), recorded))

    default = BUILT_IN_REVIEW_MODELS[0].id
    assert {(g.model, g.language) for g in recorded.groups} == {(default, "en")}


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_on_its_own_gateway_a_project_that_chose_nothing_gets_the_first_offered(
    road: str,
) -> None:
    """An installation offering Qwen reviews with Qwen — never with a Claude id its
    gateway cannot run, and never with a Claude id the gateway quietly maps to Qwen."""
    recorded = _Recorded()

    answer = await _drive(road, _servicer(_Settings({}), recorded, offer=_GATEWAY))

    assert answer.run_id, f"{road} started no review: {answer.unavailable_reason}"
    assert {(g.model, g.language) for g in recorded.groups} == {("qwen3-coder-plus", "en")}


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_a_claude_choice_on_an_installation_that_offers_qwen_is_refused(road: str) -> None:
    recorded = _Recorded()

    answer = await _drive(road, _servicer(_Settings(_CHOSEN), recorded, offer=_GATEWAY))

    assert answer.run_id == ""
    assert answer.not_started == ReviewNotStarted.SETTINGS_UNUSABLE
    assert "claude-opus-5-5" in answer.unavailable_reason
    assert recorded.runners == []


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_the_verdicts_are_signed_by_the_instruction_in_that_language(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker writes Russian only if it was SENT the Russian instruction, and the
    stored verdict is reusable only if it was SIGNED with that same text."""
    import review_service.runner as runner_module

    signed: list[Any] = []
    real = runner_module.run_review

    async def watched(**kwargs: Any) -> Any:  # noqa: ANN401
        signed.append(kwargs["reviewer"])
        return await real(**kwargs)

    monkeypatch.setattr(runner_module, "run_review", watched)

    await _drive(road, _servicer(_Settings(_CHOSEN), _Recorded()))

    assert len(signed) == 1
    reviewer = signed[0]
    assert reviewer.reviewer_class == "claude-opus-5-5"
    assert reviewer.language == "ru"
    in_tree = road != "review_supplied_diff"
    assert reviewer.prompt_text == review_instruction(in_tree=in_tree, language="ru")


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_a_choice_nobody_offers_is_refused_not_replaced(road: str) -> None:
    recorded = _Recorded()
    stale = {"review": {"model": "claude-opus-4", "language": "en"}}

    answer = await _drive(road, _servicer(_Settings(stale), recorded))

    assert answer.run_id == ""
    assert answer.not_started == ReviewNotStarted.SETTINGS_UNUSABLE
    assert "claude-opus-4" in answer.unavailable_reason
    assert "Settings" in answer.unavailable_reason, "the refusal must say where to fix it"
    assert recorded.runners == [], "a run was built under a reviewer nobody chose"


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_settings_that_could_not_be_read_are_ours_to_fix(road: str) -> None:
    recorded = _Recorded()

    answer = await _drive(
        road, _servicer(_Settings(fails=RuntimeError("state-service is down")), recorded),
    )

    assert answer.run_id == ""
    assert answer.not_started == ReviewNotStarted.SETTINGS_UNREADABLE
    assert "state-service is down" in answer.unavailable_reason
    assert recorded.runners == []


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_a_deployment_without_the_reader_says_it_is_not_wired(road: str) -> None:
    recorded = _Recorded()

    answer = await _drive(road, _servicer(None, recorded))

    assert answer.run_id == ""
    assert answer.not_started == ReviewNotStarted.NOT_WIRED
    assert recorded.runners == []


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_an_unknown_project_is_the_callers_to_fix(road: str) -> None:
    with pytest.raises(GRPCError) as raised:
        await _drive(road, _servicer(_Settings(fails=ProjectNotFoundError("no pid")), _Recorded()))

    assert raised.value.status is Status.NOT_FOUND


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _ROADS)
async def test_a_changed_choice_is_a_different_run(road: str) -> None:
    """Folded out of the run id, a request made after the choice changed would
    re-attach to a run still judging under the old reviewer."""
    before = await _DRIVERS[road](_servicer(_Settings({}), _Recorded()))
    after = await _DRIVERS[road](_servicer(_Settings(_CHOSEN), _Recorded()))
    again = await _DRIVERS[road](_servicer(_Settings(_CHOSEN), _Recorded()))

    assert isinstance(before, ReviewRunHandle)
    assert isinstance(after, ReviewRunHandle)
    assert isinstance(again, ReviewRunHandle)
    assert before.run_id != after.run_id
    assert after.run_id == again.run_id, "the same choice must keep re-attaching"


class TestTheSettingsRoads:
    """GetReviewSettings / SetReviewSettings — what the settings page reads and writes."""

    @pytest.mark.asyncio
    async def test_a_project_that_chose_nothing_is_offered_the_defaults(self) -> None:
        answer = await _servicer(_Settings({}), _Recorded()).get_review_settings(
            GetReviewSettingsRequest(project_id="pid"),
        )

        default = BUILT_IN_REVIEW_MODELS[0].id
        assert (answer.model, answer.language, answer.chosen) == (default, "en", False)
        assert [m.id for m in answer.models] == [m.id for m in BUILT_IN_REVIEW_MODELS]
        assert [m.id for m in answer.models if m.is_default] == [default]
        assert [lang.code for lang in answer.languages] == list(REVIEW_LANGUAGES)
        assert [lang.code for lang in answer.languages if lang.is_default] == ["en"]
        assert answer.unusable_reason == ""

    @pytest.mark.asyncio
    async def test_the_page_is_offered_what_the_installation_offers(self) -> None:
        answer = await _servicer(_Settings({}), _Recorded(), offer=_GATEWAY).get_review_settings(
            GetReviewSettingsRequest(project_id="pid"),
        )

        assert [(m.id, m.label) for m in answer.models] == [
            ("qwen3-coder-plus", "Qwen3 Coder Plus"), ("qwen3-max", "Qwen3 Max"),
        ]
        assert [m.id for m in answer.models if m.is_default] == ["qwen3-coder-plus"]
        assert (answer.model, answer.chosen) == ("qwen3-coder-plus", False)

    @pytest.mark.asyncio
    async def test_a_model_the_installation_does_not_offer_cannot_be_saved(self) -> None:
        store = _Settings({})

        with pytest.raises(GRPCError) as raised:
            await _servicer(store, _Recorded(), offer=_GATEWAY).set_review_settings(
                SetReviewSettingsRequest(project_id="pid", model="claude-sonnet-5", language="en"),
            )

        assert raised.value.status is Status.INVALID_ARGUMENT
        assert "qwen3-coder-plus" in str(raised.value.message)
        assert store.writes == []

    @pytest.mark.asyncio
    async def test_a_choice_is_written_as_the_projects_section_and_read_back(self) -> None:
        store = _Settings({"precommit": {"lint_command": "ruff"}})
        servicer = _servicer(store, _Recorded())

        written = await servicer.set_review_settings(
            SetReviewSettingsRequest(project_id="pid", model="claude-fable-5-1", language="de"),
        )
        read = await servicer.get_review_settings(GetReviewSettingsRequest(project_id="pid"))

        assert store.writes == [
            ("pid", "review", {"model": "claude-fable-5-1", "language": "de"}),
        ]
        for answer in (written, read):
            assert (answer.model, answer.language, answer.chosen) == (
                "claude-fable-5-1", "de", True,
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model", "language", "named"),
        [("claude-opus-4", "en", "claude-opus-4"), ("claude-sonnet-5", "xx", "xx")],
    )
    async def test_a_value_nobody_offers_is_refused_and_nothing_is_written(
        self, model: str, language: str, named: str,
    ) -> None:
        store = _Settings({})

        with pytest.raises(GRPCError) as raised:
            await _servicer(store, _Recorded()).set_review_settings(
                SetReviewSettingsRequest(project_id="pid", model=model, language=language),
            )

        assert raised.value.status is Status.INVALID_ARGUMENT
        assert named in str(raised.value.message)
        assert store.writes == []

    @pytest.mark.asyncio
    async def test_a_stored_choice_nobody_offers_comes_back_as_stored(self) -> None:
        stale = {"review": {"model": "claude-opus-4", "language": "ru"}}

        answer = await _servicer(_Settings(stale), _Recorded()).get_review_settings(
            GetReviewSettingsRequest(project_id="pid"),
        )

        assert (answer.model, answer.language, answer.chosen) == ("claude-opus-4", "ru", True)
        assert "claude-opus-4" in answer.unusable_reason

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fails", "status"),
        [
            (ProjectNotFoundError("no pid"), Status.NOT_FOUND),
            (RuntimeError("state-service is down"), Status.UNAVAILABLE),
        ],
    )
    @pytest.mark.parametrize("call", ["get", "set"])
    async def test_a_store_that_cannot_answer_is_named(
        self, fails: Exception, status: Status, call: str,
    ) -> None:
        servicer = _servicer(_Settings(fails=fails), _Recorded())

        with pytest.raises(GRPCError) as raised:
            if call == "get":
                await servicer.get_review_settings(GetReviewSettingsRequest(project_id="pid"))
            else:
                await servicer.set_review_settings(SetReviewSettingsRequest(
                    project_id="pid", model="claude-sonnet-5", language="en",
                ))

        assert raised.value.status is status

    @pytest.mark.asyncio
    async def test_a_deployment_without_the_store_is_not_wired(self) -> None:
        with pytest.raises(GRPCError) as raised:
            await _servicer(None, _Recorded()).get_review_settings(
                GetReviewSettingsRequest(project_id="pid"),
            )

        assert raised.value.status is Status.FAILED_PRECONDITION
