"""Which model reviews a project's knowledge entries (ADR-195, R-KR-38), chosen from the models the
installation offers (ADR-166), each beside how it measured on the project's own known-answer set
(R-KR-20, R-KR-39).

A project setting — section ``knowledge_review`` of the project's settings (ADR-035) — and this
module is its one reader, as `review_settings` is of the code review's section. Until R-KR-38 the
reviewer was one installation setting for every project, and the run was handed it by its
dispatcher. Now no caller names it: every knowledge review run asks review-service before it starts.

**What this does NOT do.**

* Measure anything. The measurements are graph-service's (`claim_review_calibration`); this module
  reads them as they come, the latest finished one per reviewer.
* Count a measurement made with another prompt. A measurement speaks for the prompt and the model it
  was made with, and the prompt is the one the reviewer answers with NOW: when nobody answered
  lately or the worker does not name its prompt, no measurement counts and the default is the
  installation's first model.
* Enforce anything. Whether the review runs, its second opinion and its daily budget (KC-2.18)
  are read here and enforced by those who do the work: the sweep and the dispatch skip a project
  switched off, the lease in graph-service holds the budget, the run asks the second opinion.
* Promise the default stays put. A project that chose nothing is reviewed by the best measured
  model, so a measurement that finishes can change who reviews it next — which is the point of
  R-KR-39, and which every page showing the reviewer says by ``default_because``.

## Why a stored value nobody offers is refused rather than replaced

The same reason as the code review's (`review_settings`): reviewing with another model would sign
the project's verdicts with a reviewer it did not choose, and nothing would say so.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ai_council_shared.knowledge_review import confirmation_models
from ai_council_shared.work_budget import (
    BUDGET_SOURCE_DEFAULT,
    KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
    BudgetInForce,
    budget_in_force,
    checked_budget,
)

from review_service.domain.review_settings import ReviewerOffer, UnusableReviewSettingsError

if TYPE_CHECKING:
    from ai_council_proto.ai_council.common.v1 import KnowledgeReviewQueueDiagnostics

#: The key of the project settings blob this module reads and writes — beside the code review's.
SETTINGS_SECTION = "knowledge_review"

#: Why a project that chose nothing is reviewed by the model it is.
DEFAULT_MEASURED = "measured"
DEFAULT_OFFERED = "offered"


@dataclass(frozen=True)
class Measurement:
    """How one model measured on the project's known-answer set, as graph-service scored it.

    Two things are read off it, and both are graph-service's as they come. The precision of «replaced»
    ranks the models for the default (`default_reviewer`) and stays here: the settings page has no
    decision it informs (KR-33). The R-KR-51 verdict — does this reviewer need a second opinion — is
    the one measured answer a knob of the page asks for, so it travels to the page beside the knob,
    never decided again here: a second copy of the rule would agree with panel 07 until the day the
    rule changes.
    """

    #: Unset when nothing replaced, or nothing unreplaced, was answered: not a number.
    precision_lower: float | None = None
    probes: int = 0
    finished_at: str = ""
    #: R-KR-51 as graph-service decided it: more than five wrong marks per hundred statements the code
    #: proves — a second opinion is needed. None while not measured or not judged.
    second_opinion_needed: bool | None = None
    #: Why R-KR-51 is not judged on this measurement; "" when it is, or when nothing was measured.
    code_task_not_judged: str = ""
    #: The statements the code proves true answered and marked (the wrong marks), and those it proves
    #: false answered and marked — the control, without which a low share says nothing.
    fixture_holds: int = 0
    fixture_wrong: int = 0
    fixture_outdated: int = 0
    fixture_outdated_marked: int = 0
    #: The control held; None below the answers it is judged from.
    fixture_control: bool | None = None


@dataclass(frozen=True)
class Measurements:
    """What a project's reviewers measured, for the prompt the reviewer answers with now."""

    #: Per model id, the latest finished measurement made with the current prompt.
    by_model: Mapping[str, Measurement] = field(default_factory=dict)
    #: The prompt a measurement counts for; "" — none counts.
    current_prompt: str = ""


@dataclass(frozen=True)
class KnowledgeReviewer:
    """How a project's knowledge is reviewed: by which model, whether at all, with which second
    opinion and how many entries a day (KC-2.18)."""

    model: str
    chosen: bool
    #: Why the default is the default — `DEFAULT_MEASURED` or `DEFAULT_OFFERED`.
    default_because: str
    #: Switched off, the project's knowledge is not reviewed: nothing is raised or handed out (R-KR-52).
    enabled: bool = True
    #: The model asked, blind to the first answer, about every verdict that sets a mark; "" — off,
    #: the default (R-KR-51): marks then apply on their own (KC-2.19).
    second_opinion: str = ""
    #: The budget IN FORCE — entries handed to the reviewer per UTC day; None only when there is no
    #: limit, which since KR-6 a person chose. What a project that chose nothing gets is
    #: `KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT` (R-KR-53, KR-6).
    daily_budget: int | None = KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT
    #: Where `daily_budget` came from: `BUDGET_SOURCE_DEFAULT`, `_CHOSEN` or `_UNLIMITED`. A number
    #: alone cannot tell "nobody chose" from "somebody chose this much", and the page needs both.
    budget_source: str = BUDGET_SOURCE_DEFAULT
    #: The installation's default, so a page can name it beside whatever the project chose.
    budget_default: int = KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT


@dataclass(frozen=True)
class KnowledgeQueue:
    """What a project's knowledge review has waiting and spent since the UTC day began."""

    waiting: int
    probes_waiting: int
    spent_today: int
    #: Of ``spent_today``, the calibration probes — the measurement's share of the day's budget,
    #: counted inside it (KR-18).
    probes_today: int = 0
    #: Of ``waiting``, what a person asked for: taken first and outside the budget (R-KR-53).
    requested: int = 0
    #: Of ``waiting``, what the hook showed agents whole or quoted in the last ``read_window_days``
    #: days — taken next (KR-9). 0 days: graph-service was not told over how many.
    read_waiting: int = 0
    read_window_days: int = 0
    #: KR-27: of ``waiting``, the code tasks and the pairs; of ``spent_today``, the code tasks and the
    #: pairs beside ``probes_today``. None: a graph-service older than the fields did not say.
    waiting_code: int | None = None
    waiting_pairs: int | None = None
    taken_today_code: int | None = None
    taken_today_pairs: int | None = None
    diagnostics: KnowledgeReviewQueueDiagnostics | None = None


def ranked_models(offer: ReviewerOffer, measurements: Measurements) -> tuple[str, ...]:
    """The offered models the default is chosen among, best first (R-KR-39): those measured on the
    current prompt with a precision to rank by — ties to the one offered first. A model measured with
    nothing to bound ranks nothing, and a set answered by several models is no offered model's.

    The one rule of who competes for the default: `default_reviewer` takes its first, and the settings
    page says how many there were (KR-33) — «the only one measured» or «the best of N».
    """
    ranked = sorted(
        (
            (measured.precision_lower, -position, model_id)
            for position, model_id in enumerate(offer.ids)
            if (measured := measurements.by_model.get(model_id)) is not None
            and measured.precision_lower is not None
        ),
        reverse=True,
    )
    return tuple(model_id for _, _, model_id in ranked)


def default_reviewer(offer: ReviewerOffer, measurements: Measurements) -> tuple[str, str]:
    """The model a project that chose nothing is reviewed by, and why (R-KR-39).

    The offered model with the highest measured precision (`ranked_models`); ties go to the one offered
    first. With nothing measured — or measured without a bound — the installation's first model.
    """
    ranked = ranked_models(offer, measurements)
    if ranked:
        return ranked[0], DEFAULT_MEASURED
    return offer.default, DEFAULT_OFFERED


def checked_model(model: object, offer: ReviewerOffer) -> str:
    """``model`` as a knowledge reviewer, or a refusal naming what is offered.

    The ONE rule for what may be stored and what may be read: a value refused on the way in cannot
    be read back, and a value that could be written can always be read.
    """
    if not isinstance(model, str) or model not in offer.ids:
        msg = (
            f"the knowledge review model {model!r} is not offered on this installation; choose "
            f"one of {', '.join(offer.ids)}"
        )
        raise UnusableReviewSettingsError(msg)
    return model


def checked_second_opinion(model: object, offer: ReviewerOffer, *, reviewer: str = "") -> str:
    """``model`` as the second opinion — "" is off — or a refusal naming what may be chosen.

    Offered by the installation, and of another family than ``reviewer``: a model asked again about
    its own verdict is no second opinion (`confirmation_models`, the rule the run applies too).
    """
    if model == "":
        return ""
    if not isinstance(model, str) or model not in offer.ids:
        msg = (
            f"the second opinion model {model!r} is not offered on this installation; choose one of "
            f"{', '.join(offer.ids)}, or none"
        )
        raise UnusableReviewSettingsError(msg)
    if reviewer and not confirmation_models([model], [reviewer]):
        msg = (
            f"the second opinion {model!r} is of the reviewer's own family ({reviewer}); choose a "
            "model of another family, or none"
        )
        raise UnusableReviewSettingsError(msg)
    return model


def _checked_enabled(value: object) -> bool:
    if not isinstance(value, bool):
        msg = f"whether knowledge review is enabled is yes or no, not {value!r}"
        raise UnusableReviewSettingsError(msg)
    return value


def _in_force(stored: Mapping[str, object]) -> BudgetInForce:
    """The daily budget ``stored`` puts in force, or a refusal in the words a settings page shows."""
    try:
        return budget_in_force(stored, "daily_budget", KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT)
    except ValueError as exc:
        raise UnusableReviewSettingsError(str(exc)) from exc


def _checked_budget(value: object) -> int:
    """``value`` as a budget a person chose — a positive whole number. "No limit" does not come
    through here: it is `with_changes`'s ``no_limit``, so the two cannot be confused for each other."""
    try:
        checked = checked_budget(value)
    except ValueError as exc:
        raise UnusableReviewSettingsError(str(exc)) from exc
    if checked is None:  # pragma: no cover — only None reaches it, and no caller passes None
        msg = "a chosen daily budget is a number; for no limit, choose no limit"
        raise UnusableReviewSettingsError(msg)
    return checked


def read_knowledge_reviewer(
    project_settings: Mapping[str, object], offer: ReviewerOffer, measurements: Measurements,
) -> KnowledgeReviewer:
    """The project's knowledge review settings, from its settings blob, its installation's offer and
    how each offered model measured. A stored value nobody can use is refused, never replaced."""
    model_default, because = default_reviewer(offer, measurements)
    section = project_settings.get(SETTINGS_SECTION)
    if section is None:
        return KnowledgeReviewer(model=model_default, chosen=False, default_because=because)
    if not isinstance(section, Mapping):
        msg = f"the project's knowledge review settings are not an object: {section!r}"
        raise UnusableReviewSettingsError(msg)
    model = checked_model(section["model"], offer) if "model" in section else model_default
    budget = _in_force(section)
    return KnowledgeReviewer(
        model=model, chosen="model" in section, default_because=because,
        enabled=_checked_enabled(section.get("enabled", True)),
        second_opinion=checked_second_opinion(section.get("second_opinion", ""), offer),
        daily_budget=budget.budget, budget_source=budget.source,
    )


def with_changes(
    section: object,
    *,
    offer: ReviewerOffer,
    reviewer_default: str = "",
    model: str | None = None,
    enabled: bool | None = None,
    second_opinion: str | None = None,
    daily_budget: int | None = None,
    clear_budget: bool = False,
    no_limit: bool = False,
) -> dict[str, object]:
    """The section ``section`` becomes with only the named changes — each checked by the rule its
    read applies, so what is written can always be read back. A default is not stored: the switch
    on and no second opinion leave their keys out, and ``clear_budget`` takes the budget back to the
    installation's default by removing its key. ``no_limit`` is the OTHER budget choice and is
    stored, as None: since KR-6 an absent key means "nobody chose" and None means "no limit", so
    naming a number and ``no_limit`` at once is refused rather than guessed. ``reviewer_default`` is
    the model a project that chose none is reviewed by — the family a second opinion must not share.
    """
    stored: dict[str, object] = dict(section) if isinstance(section, Mapping) else {}
    if model is not None:
        stored["model"] = checked_model(model, offer)
    if enabled is not None:
        stored["enabled"] = enabled
        if enabled:
            del stored["enabled"]
    if second_opinion is not None:
        stored["second_opinion"] = second_opinion
    if second_opinion is not None or model is not None:
        # The pair is judged as it will stand: a new reviewer of the second opinion's family makes
        # it no second opinion, exactly as a second opinion of the reviewer's family does.
        reviewer = str(stored.get("model") or reviewer_default)
        stored["second_opinion"] = checked_second_opinion(
            stored.get("second_opinion", ""), offer, reviewer=reviewer,
        )
        if not stored["second_opinion"]:
            del stored["second_opinion"]
    if no_limit and daily_budget is not None:
        msg = (
            f"a daily budget of {daily_budget} and no limit were both named; choose one — a number, "
            "or no limit"
        )
        raise UnusableReviewSettingsError(msg)
    if no_limit:
        stored["daily_budget"] = None
    elif clear_budget:
        stored.pop("daily_budget", None)
    elif daily_budget is not None:
        stored["daily_budget"] = _checked_budget(daily_budget)
    return stored
