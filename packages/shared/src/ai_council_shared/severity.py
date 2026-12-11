"""The one severity scale, shared by every kind of finding.

Analyzer findings (SonarQube and the native smells) and review findings land in
the same unified feed, so they must be sortable against each other. Two
vocabularies for one idea drift invisibly — each looks right on its own — which
is why this lives in one place rather than in each producer.

The scale predates review and is live: measured on this deployment's Neo4j,
2026-09-01, ``medium 28046 · high 2501 · low 2345 · info 267 · critical 21``. So
review adopts it; it does not get a scale of its own.

``ai_council_plugins.providers.types`` re-exports ``Severity``, so every existing
importer keeps working unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum


class Severity(StrEnum):
    """Normalized severity, WORST FIRST — the declaration order IS the ranking.

    Providers map their own scale onto this one. Declaration order is used
    directly rather than restated in a list beside it: a second list is the
    hand-maintained registry the project forbids, and a member missing from it
    would sort arbitrarily instead of failing.
    """

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class _WorstFirst:
    """Sorts worst first, and exposes the rank the sort uses.

    The rank is public because a caller sorting something of its own — a finding
    beside its severity, say — must be able to use the SAME ordering rather than
    reproduce it. Reproducing it is how the second vocabulary starts.
    """

    def __init__(self) -> None:
        self._rank = {member: index for index, member in enumerate(Severity)}

    def rank(self, severity: Severity) -> int:
        return self._rank[severity]

    def __call__(self, severities: Iterable[Severity]) -> Sequence[Severity]:
        return sorted(severities, key=self.rank)


#: Sort severities worst first; ``worst_first.rank`` is the key for sorting
#: anything else by severity. Stable, so equal severities keep arrival order.
worst_first = _WorstFirst()
