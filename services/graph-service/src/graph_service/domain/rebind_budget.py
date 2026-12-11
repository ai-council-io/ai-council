"""The wall-clock the two whole-project rebinds give themselves: knowledge, and conventions.

Both run after every analysis as separate activities under the SAME allowance
(``orchestrator_service.activities.rebind_conventions.REBIND_ACTIVITY_BUDGET_S``, two minutes), and
the orchestrator swallows either one's failure as "(non-critical)". So each must return under its
own budget, stating its coverage, rather than be killed by its caller and say nothing. One number
for both, because the relationship to the caller's allowance is the same for both.
"""
from __future__ import annotations

#: Wall-clock a full rebind gives itself, in seconds.
#:
#: Deliberately BELOW the caller's ``start_to_close_timeout``. Whoever raises that budget must raise
#: this one too — the point is that the domain function returns first, so the caller gets a coverage
#: figure instead of a corpse. The relationship is pinned by a test on each side.
#:
#: The budget is checked between units of work, so what it bounds is where a unit may START; a unit
#: that can outlast the remaining margin must bound itself (the knowledge pass counts an entry's
#: patterns under the deadline before touching the entry, and each count is bounded by its own
#: ``PATTERN_COUNT_BUDGET_S`` as well). Measured history:
#:
#:   2026-08-23, ai_council, knowledge   1.59 s per entry without the fqn TEXT index (~26 min for
#:                                       991, ~8 % fit); ~26 s TOTAL with the CONTAINS prefilter
#:   2026-09-23, big-crm (prod)    both rebinds hit the two-minute cap in every analysis since
#:                                       2026-09-20. Knowledge: the planner had stopped choosing the
#:                                       TEXT index (325 ms per count against 3.6 ms pinned — ~700 s
#:                                       for the 1 959 literal-bearing patterns against 19.6 s), and
#:                                       the entry at the head of the order carried `.*`, whose count
#:                                       never finished — so every pass rebound ZERO entries. Both
#:                                       fixed by pinning the plan and bounding each count (ADR-137)
REBIND_BUDGET_S = 100.0
