"""A project's daily budget for agent work — knowledge review, ticket distillation (KC-2.18, R-KR-53).

What it does NOT do: count anything. Each queue counts what it spent in its own store — graph-service
the entries handed to the reviewer, state-service the tickets distilled — and this module only says
where a day starts and what is left of a budget. A day is a UTC day for every installation: one
answer to "what is today" for the queue that enforces the budget and the page that shows it, which a
per-installation time zone would have to carry to both.

A budget is a positive whole number, or none — no limit. Zero is not a budget: a person who wants
the work stopped switches it off, and a budget of 0 would read as "on, and never runs".

**The DEFAULT belongs to the caller, and an absent key is not the absence of a limit** (KR-6). Until
2026-10-20 the two were one value: a section with no ``daily_budget`` key read as None, which the
queue enforces as "no limit", so every installation shipped with knowledge review uncapped — the
evening of 2026-10-16 spent ~17 % of the subscription's weekly allowance in four hours and nothing
stopped a repeat (`knowledge/note/180bf07030b144ceb11b21b5440a97e8`). `budget_in_force` separates
the three cases the page and the queue need to tell apart: the key is absent (the installation's
default applies), it holds None (a person chose no limit), or it holds a number (a person chose it).
Knowledge review's default is `KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT`; ticket distillation passes
None and behaves exactly as before.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

#: When a day's budget starts again, in the words the settings page shows.
BUDGET_RESETS_AT = "00:00 UTC"

#: Entries a project's knowledge review is given per UTC day when nobody chose (KR-6). 150 is the
#: safety catch, not a tuned number: at the measured ~178 500 input tokens a task (2026-10-18,
#: `knowledge/note/af32cd999be9447ea576ee94f28b6790`) it is ~27 M input tokens a day — about 6 % of
#: the subscription's weekly allowance per day, against the ~17 % ONE evening of ~420 tasks spent
#: uncapped on 2026-10-16. It is reviewed by measurement once a task costs less (KR-8), by raising
#: the project's setting or this constant; the number is deliberately one place.
KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT: Final = 150

#: Where the budget in force came from — what the settings page tells a person, and the one thing a
#: bare number cannot say.
BUDGET_SOURCE_DEFAULT: Final = "default"
BUDGET_SOURCE_CHOSEN: Final = "chosen"
BUDGET_SOURCE_UNLIMITED: Final = "unlimited"


@dataclass(frozen=True)
class BudgetInForce:
    """The budget that applies, and why it applies."""

    #: What the queue enforces: a number, or None for no limit.
    budget: int | None
    #: One of `BUDGET_SOURCE_DEFAULT`, `BUDGET_SOURCE_CHOSEN`, `BUDGET_SOURCE_UNLIMITED`.
    source: str


def budget_in_force(stored: Mapping[str, object], key: str, default: int | None) -> BudgetInForce:
    """The budget ``stored`` puts in force under ``key``, and where it came from.

    Three cases, and telling them apart is the whole purpose: no key — ``default``, and the page
    says so; a stored ``None`` — no limit, which a person chose; a stored number — checked by
    `checked_budget`, so a value that cannot be read back is refused rather than replaced.
    """
    if key not in stored:
        return BudgetInForce(budget=default, source=BUDGET_SOURCE_DEFAULT)
    value = stored[key]
    if value is None:
        return BudgetInForce(budget=None, source=BUDGET_SOURCE_UNLIMITED)
    return BudgetInForce(budget=checked_budget(value), source=BUDGET_SOURCE_CHOSEN)


def day_start(moment: datetime) -> datetime:
    """The start of the UTC day ``moment`` falls in. A naive moment is read as UTC."""
    at = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    at = at.astimezone(UTC)
    return at.replace(hour=0, minute=0, second=0, microsecond=0)


def checked_budget(value: object) -> int | None:
    """``value`` as a daily budget — a positive whole number, or None for no limit — or a refusal."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = (
            f"a daily budget is a whole number of at least 1, or none for no limit — not {value!r}. "
            "To stop the work, switch it off"
        )
        raise ValueError(msg)
    return value


def budget_left(budget: int | None, spent: int) -> int | None:
    """What is left of ``budget`` after ``spent`` today — None when there is no limit, never below 0."""
    if budget is None:
        return None
    return max(0, budget - max(0, spent))
