"""How a project's tickets are distilled into knowledge (ADR-056, KC-2.18): whether at all, by which
model, and how many tickets a UTC day.

A project setting — section ``ticket_distill`` of the project's settings (ADR-035), beside the code
review's and the knowledge review's — and this module is its one reader. The models are the ones
the installation offers (ADR-166): one list, one rule that a stored model nobody offers is refused
rather than replaced, whichever work asks. Until KC-2.18 the model was the host worker's own
setting and nothing on any page said which one it was.

**What this does NOT do.**

* Enforce anything. The ticket sweep reads this before it hands a project's tickets to the agent:
  switched off, it hands none and they wait; the budget cuts the batch to what is left of the day.
* Measure a model. Ticket distillation has no known-answer set; a project that chose nothing is
  distilled by the installation's first model, and the page says it is the default.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ai_council_shared.work_budget import budget_in_force, checked_budget

from review_service.domain.review_settings import ReviewerOffer, UnusableReviewSettingsError

#: The key of the project settings blob this module reads and writes.
SETTINGS_SECTION = "ticket_distill"


@dataclass(frozen=True)
class TicketDistiller:
    """How a project's tickets are distilled."""

    model: str
    #: False when the project never chose: ``model`` is then the installation's first.
    chosen: bool
    #: Switched off, no ticket of the project is handed to the agent (R-KR-52).
    enabled: bool = True
    #: Tickets handed to the agent per UTC day; None — no limit, the default (R-KR-53).
    daily_budget: int | None = None


@dataclass(frozen=True)
class TicketQueue:
    """What a project's ticket distillation has waiting and spent since the UTC day began."""

    waiting: int
    spent_today: int


def checked_model(model: object, offer: ReviewerOffer) -> str:
    """``model`` as the model that distills, or a refusal naming what is offered — the one rule for
    what may be stored and what may be read."""
    if not isinstance(model, str) or model not in offer.ids:
        msg = (
            f"the ticket distillation model {model!r} is not offered on this installation; choose "
            f"one of {', '.join(offer.ids)}"
        )
        raise UnusableReviewSettingsError(msg)
    return model


def _checked_enabled(value: object) -> bool:
    if not isinstance(value, bool):
        msg = f"whether tickets are distilled is yes or no, not {value!r}"
        raise UnusableReviewSettingsError(msg)
    return value


def _checked_budget(value: object) -> int | None:
    """``value`` as a daily budget for distillation, or a refusal naming the work."""
    try:
        return checked_budget(value)
    except ValueError as exc:
        msg = f"the ticket distillation daily budget: {exc}"
        raise UnusableReviewSettingsError(msg) from exc


def _in_force(stored: Mapping[str, object]) -> int | None:
    """The daily budget ``stored`` puts in force. The DEFAULT here is None — no limit — which KR-6
    left alone: it gave knowledge review a finite default and kept ONE reading rule for both, so
    the two defaults are a parameter rather than two copies of the rule."""
    try:
        return budget_in_force(stored, "daily_budget", None).budget
    except ValueError as exc:
        msg = f"the ticket distillation daily budget: {exc}"
        raise UnusableReviewSettingsError(msg) from exc


def read_ticket_distiller(project_settings: Mapping[str, object], offer: ReviewerOffer) -> TicketDistiller:
    """The project's ticket distillation settings. A stored value nobody can use is refused, never
    replaced."""
    section = project_settings.get(SETTINGS_SECTION)
    if section is None:
        return TicketDistiller(model=offer.default, chosen=False)
    if not isinstance(section, Mapping):
        msg = f"the project's ticket distillation settings are not an object: {section!r}"
        raise UnusableReviewSettingsError(msg)
    return TicketDistiller(
        model=checked_model(section["model"], offer) if "model" in section else offer.default,
        chosen="model" in section,
        enabled=_checked_enabled(section.get("enabled", True)),
        daily_budget=_in_force(section),
    )


def as_stored(section: object, offer: ReviewerOffer) -> TicketDistiller:
    """A section some value of which nobody can use, shown as it is stored — never replaced."""
    stored = section if isinstance(section, Mapping) else {}
    budget = stored.get("daily_budget")
    return TicketDistiller(
        model=str(stored.get("model", offer.default)), chosen="model" in stored,
        enabled=stored.get("enabled", True) is not False,
        daily_budget=budget if isinstance(budget, int) and not isinstance(budget, bool) else None,
    )


def with_ticket_changes(
    section: object,
    *,
    offer: ReviewerOffer,
    model: str | None = None,
    enabled: bool | None = None,
    daily_budget: int | None = None,
    clear_budget: bool = False,
) -> dict[str, object]:
    """The section ``section`` becomes with only the named changes, each checked by the rule its read
    applies. A default is not stored: the switch on and no limit leave their keys out."""
    stored: dict[str, object] = dict(section) if isinstance(section, Mapping) else {}
    if model is not None:
        stored["model"] = checked_model(model, offer)
    if enabled is not None:
        stored["enabled"] = enabled
        if enabled:
            del stored["enabled"]
    if clear_budget:
        stored.pop("daily_budget", None)
    elif daily_budget is not None:
        stored["daily_budget"] = _checked_budget(daily_budget)
    return stored
