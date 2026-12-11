"""What review-service is BUILT with, on the configuration the product ships.

Every road in this service is optional at the constructor: a `ReviewRunner` with
``hunks=None`` still reviews a diff it is handed, and a `ReviewServicer` with
``measurer=None`` still answers `GetReviewState`. That is deliberate — the
supplied-diff roads genuinely have no measurer to give — and it is also why a
piece nobody wired produces no error anywhere. `ReviewBranch` would answer "this
review-service was started without a change measurer" on every call, forever,
and the sentence would read like a deployment note rather than a defect.

So this gate asks the one question no unit test of either class can: on the
composition `main` actually builds, is anything still `None`?

## The expectation is DERIVED, never listed

The subjects are read from the two constructors — every parameter whose default
is ``None`` — so a road added next month fails this gate until somebody decides
about it out loud. A hand-written list here would be written by whoever forgot
the wiring, and would forget the same thing.

## What it does NOT do

It proves nothing about whether Temporal answers, whether the orchestrator hosts
the workflows, or whether a review can complete. Every client below connects
lazily, which is what lets this run with no network at all; the price is that
"wired" is the whole claim. Reachability past this point is the smoke gate's
question, not this file's.
"""
from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.forge.v1 import ForgeServiceStub
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from review_service import main as service_main
from review_service.change_measurer import MeasuredHunkReader
from review_service.domain.review_settings import (
    ReviewerOffer,
    ReviewModel,
    ReviewModelsSettingError,
    ReviewSettings,
)
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer


def _optional_collaborators(cls: type) -> tuple[str, ...]:
    """Constructor parameters this class will accept as ``None``."""
    return tuple(
        name
        for name, param in inspect.signature(cls.__init__).parameters.items()
        if name != "self" and param.default is None
    )


class _Recorder:
    """Stands in for a composed object and keeps what it was built with."""

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> tuple[
    dict[str, object], dict[str, object],
]:
    """Build the shipped composition and report what each class was handed.

    The two classes are replaced rather than introspected afterwards: what the
    gate is about is the ARGUMENTS `main` passes, and reading them back off
    private attributes would be a second statement of the same fact, kept in
    step by nobody.
    """
    monkeypatch.setattr(service_main, "ReviewServicer", _Recorder)
    monkeypatch.setattr(service_main, "ReviewRunner", _Recorder)

    servicer = cast(Any, service_main.build_servicer(
        cast(GraphServiceStub, object()),
        cast(ForgeServiceStub, object()),
        cast(StateServiceStub, object()),
    ))
    make_runner = cast(
        Callable[..., Any], servicer.kwargs["make_runner"],
    )
    runner = make_runner(settings=_CHOSEN)
    return servicer.kwargs, runner.kwargs


#: A choice no default equals, so a factory that ignored it cannot pass by luck.
_CHOSEN = ReviewSettings(model="claude-opus-5-5", language="ru")


def test_the_servicer_this_process_serves_has_every_road_wired(
    built: tuple[dict[str, object], dict[str, object]],
) -> None:
    servicer_kwargs, _ = built
    for name in _optional_collaborators(ReviewServicer):
        assert servicer_kwargs.get(name) is not None, (
            f"main() left ReviewServicer.{name} at None, so every request that "
            f"needs it answers 'this review-service was started without ...' on "
            f"the configuration the product ships"
        )


def test_the_runner_every_run_uses_has_every_road_wired(
    built: tuple[dict[str, object], dict[str, object]],
) -> None:
    _, runner_kwargs = built
    for name in _optional_collaborators(ReviewRunner):
        assert runner_kwargs.get(name) is not None, (
            f"make_runner left ReviewRunner.{name} at None, so the capability "
            f"behind it is written and not shipped"
        )


def test_the_measurer_the_servicer_asks_is_the_one_the_runner_reads_through(
    built: tuple[dict[str, object], dict[str, object]],
) -> None:
    """One client, two questions — and they must be the same client.

    Not tidiness: a second `TemporalChangeMeasurer` would be a second lazy
    connection to the same server, and the run's late read could then succeed
    against a Temporal the servicer's measurement had already failed against.
    Two answers to "can this deployment measure anything", with nothing holding
    them together.

    Read off the ARGUMENTS both were built with rather than off their
    attributes: what is being pinned is one composition decision, and asking
    each object what it kept would be a second statement of it.
    """
    servicer_kwargs, runner_kwargs = built

    reader = runner_kwargs["hunks"]
    assert isinstance(reader, MeasuredHunkReader), (
        "the runner's late read must go through the measurer, not through some "
        "other reader that answers the same shape"
    )
    assert reader._measurer is servicer_kwargs["measurer"]  # noqa: SLF001


def test_the_runner_reviews_as_the_project_chose(
    built: tuple[dict[str, object], dict[str, object]],
) -> None:
    """The factory is handed the project's choice; it must not keep a reviewer of its own.

    `model` and `language` have no default on `ReviewRunner`, so the gate above
    cannot see them: a factory that passed constants would be fully "wired" and
    would review every project with one reviewer in one language (ADR-165).
    """
    _, runner_kwargs = built
    assert (runner_kwargs["model"], runner_kwargs["language"]) == (
        _CHOSEN.model, _CHOSEN.language,
    ), "make_runner built the runner with a reviewer the project did not choose"


class TestTheOfferIsTheInstallations:
    """What a project may choose from is read from ``AI_COUNCIL_REVIEW_MODELS`` (ADR-166)
    by the composition `main` builds — not by a default somewhere downstream of it."""

    @staticmethod
    def _offer_built_with(monkeypatch: pytest.MonkeyPatch, value: str) -> object:
        monkeypatch.setattr(service_main.settings, "review_models", value)
        monkeypatch.setattr(service_main, "ReviewServicer", _Recorder)
        servicer = cast(Any, service_main.build_servicer(
            cast(GraphServiceStub, object()),
            cast(ForgeServiceStub, object()),
            cast(StateServiceStub, object()),
        ))
        return servicer.kwargs["offer"]

    def test_the_gateway_models_the_installation_names_are_offered(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        offer = self._offer_built_with(monkeypatch, "qwen3-coder-plus=Qwen3 Coder Plus")

        assert offer == ReviewerOffer(
            models=(ReviewModel(id="qwen3-coder-plus", label="Qwen3 Coder Plus"),),
        )

    def test_an_installation_that_names_none_offers_the_built_in_list(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert self._offer_built_with(monkeypatch, "") == ReviewerOffer.built_in()

    def test_a_list_that_cannot_be_read_stops_the_service(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        with pytest.raises(ReviewModelsSettingError, match="AI_COUNCIL_REVIEW_MODELS"):
            self._offer_built_with(monkeypatch, "qwen3-max,,")
