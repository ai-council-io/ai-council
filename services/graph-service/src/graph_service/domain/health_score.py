"""Project health score — ISO 25010 composite across all sources (ADR-040).

Blends four dimensions (Maintainability, Reliability, Security, Structure) into a
single 0-10 score. Each takes the WORSE of the native L9 score and the external engine's
rating, so an external vulnerability/bug cannot be hidden by a clean native verdict. Any
unresolved CRITICAL issue hard-caps the score below "green" — a project with an open
critical hole is not healthy.

## What it does not do: invent a dimension

A dimension nothing measured is `None` in the breakdown and is LEFT OUT: its weight is shared
among the measured ones. It used to take a value anyway — security was L9's constant 0.5, an
attribute with no row read 1.0 ("no signal, no penalty"), structure was 1.0 on a project with no
package dependencies at all — so the score of every native-only project was a quarter made up.
With nothing measured there is no score and no colour: a cap or a colour on no evidence is a
verdict nobody earned.

## What it does not do: drop a rating that describes other code

An external rating is fused whether or not it describes the code the native scores describe —
the owner's decision on 2026-10-21, after a SonarQube rating from a scan two months old set
Reliability and Security to 0% beside a native analysis of that morning. What changed is that the
answer now SAYS so: `provenance` names, per dimension, the source that decided it, the native
value, and the external rating as its letter with the revision and date of its analysis and
`current` — `True` when every unit's revision is the commit the native scores were computed from,
`False` when one differs, `None` when either side does not name its commit. It cannot tell WHY a
rating lags (the source switched off for the project, a failed scan, a replaced instance); it
only knows that it does.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.graph_labels import project_scope_match

from graph_service.domain import dependencies, quality
from graph_service.repository import Neo4jRepository

# Dimension weights. Security + Reliability together = half the score: "does it
# work and is it safe" matter as much as "is it maintainable".
_W_MAINTAINABILITY = 0.30
_W_RELIABILITY = 0.25
_W_SECURITY = 0.25
_W_STRUCTURE = 0.20

# Any critical issue caps the score here — strictly below the green threshold
# (7.0). You cannot be "healthy" with an open critical vulnerability.
_CRITICAL_GATE_CEILING = 5.9

# External engine A-E rating (1.0=A best … 5.0=E worst) → normalized 0-1 (higher
# better). SonarQube reliability_rating / security_rating use this scale.
_RATING_BEST, _RATING_WORST = 1.0, 5.0
_RATING_LETTERS = "ABCDE"

# Source-neutral dimension → the external rating measure that informs it.
# SonarQube exposes A-E ratings per ISO axis; we take the worse of native + this.
_RATING_METRIC = {
    "maintainability": "sqale_rating",
    "reliability": "reliability_rating",
    "security": "security_rating",
}

CRITICAL_ISSUES_CYPHER = (
    # Unified across native :ArchSmell and external :Finding (source is metadata).
    # Native L8 never emits critical, so on a native-only project this is 0 and
    # the gate never fires — optionality preserved. `:Entity` is the index key (ADR-117): the label
    # disjunction alone planned as a union scan of every smell and finding in the store.
    "MATCH (n:Entity {project_id: $pid}) "
    "WHERE (n:ArchSmell OR n:Finding) "
    "AND toLower(coalesce(n.severity, 'medium')) = 'critical' "
    "RETURN count(n) AS critical"
)


#: The commit(s) the native L9 scores were computed from — written by analysis-worker
#: (`analysed_heads`) on every `QualityAssessment` as JSON `{scan_unit: commit}`.
NATIVE_HEADS_CYPHER = (
    project_scope_match("q", "QualityAssessment")
    + "AND q.analyzed_heads IS NOT NULL "
    "RETURN DISTINCT q.analyzed_heads AS analyzed_heads"
)

#: External critical findings per scan unit and the revision of the analysis that produced them.
#: Native smells carry `source = 'ai-council'` and a model's review findings carry no `source`;
#: neither comes from an external analysis, so neither has a revision to compare.
CRITICAL_CURRENCY_CYPHER = (
    project_scope_match("n", "Finding")
    + "AND NOT coalesce(n.source, '') IN ['', 'ai-council'] "
    "AND toLower(coalesce(n.severity, 'medium')) = 'critical' "
    "RETURN coalesce(n.scan_unit, '') AS unit, n.revision AS revision, count(*) AS n"
)


async def get_health_score(
    repo: Neo4jRepository,
    project_id: str,
) -> dict[str, Any]:
    """Compute the aggregate project health score (0-10) on demand."""
    (
        quality_data, measures_data, dsm_data, critical_rows, head_rows, currency_rows,
    ) = await asyncio.gather(
        quality.get_quality_scores(repo, project_id),
        quality.get_measures(repo, project_id),
        dependencies.get_dsm(repo, project_id),
        repo.query(CRITICAL_ISSUES_CYPHER, pid=project_id),
        repo.query(NATIVE_HEADS_CYPHER, pid=project_id),
        repo.query(CRITICAL_CURRENCY_CYPHER, pid=project_id),
    )
    critical_issues = (
        int(critical_rows[0].get("critical", 0)) if critical_rows else 0
    )
    native_heads = _native_heads(head_rows)
    return _compute(
        quality_data, measures_data, dsm_data, critical_issues,
        CommitCurrency(native_heads, _not_current(currency_rows, native_heads)),
    )


def _not_current(rows: list[dict[str, Any]], native_heads: dict[str, str]) -> int:
    """Critical findings per unit whose analysis is not CONFIRMED to be of the native commit."""
    return sum(
        int(row.get("n") or 0) for row in rows
        if _unit_current(row.get("revision"), native_heads.get(str(row.get("unit") or ""))) is not True
    )


def _native_heads(rows: list[dict[str, Any]]) -> dict[str, str]:
    """The native commits, or `{}` when no quality node names one — or when they disagree.

    Every quality node of one L9 run carries the same heads. Two distinct values mean a node from
    an older run survived beside the new ones, and then the native commit is ambiguous: unknown,
    not whichever row the store happened to return first.
    """
    values = {str(row.get("analyzed_heads")) for row in rows if row.get("analyzed_heads")}
    if len(values) != 1:
        return {}
    try:
        heads = json.loads(values.pop())
    except ValueError:
        return {}
    return {str(unit): str(sha) for unit, sha in heads.items()} if isinstance(heads, dict) else {}


def _unit_current(revision: object, native_head: str | None) -> bool | None:
    """One unit: does its analysis describe the native commit? `None` when either side is silent."""
    if not revision or not native_head:
        return None
    return revision == native_head


def _clamp01(value: float) -> float:
    return min(max(value, 0.0), 1.0)


def _iso_overall(quality_data: dict[str, Any], attribute: str) -> float | None:
    """Native L9 overall score (0-1) for an ISO attribute, or `None` when it was not measured.

    Prefers the explicit overall entry (``sub_attribute`` None or "overall") — which carries
    `None` when L9 could not measure the attribute — else averages the measured sub-scores.
    An attribute with no row at all is not measured: it used to read 1.0, "no signal means no
    penalty", which is a pass nobody earned.
    """
    entries = [
        qs for qs in quality_data.get("quality_scores", [])
        if str(qs.get("attribute", "")).lower() == attribute
    ]
    for qs in entries:
        sub = qs.get("sub_attribute")
        if sub is None or str(sub).lower() == "overall":
            return _score01(qs.get("score"))
    measured = [score for qs in entries if (score := _score01(qs.get("score"))) is not None]
    return sum(measured) / len(measured) if measured else None


def _score01(value: object) -> float | None:
    """A stored score clamped to 0-1, or `None` for an absent one — never `float(None)`."""
    if not isinstance(value, (int, float, str)):
        return None
    try:
        return _clamp01(float(value))
    except ValueError:
        return None


def _external_rating(
    measures_data: dict[str, Any], metric_key: str, native_heads: dict[str, str],
) -> dict[str, Any] | None:
    """The first source's A-E rating for `metric_key` — its letter, its normalized 0-1 value and
    the analysis it comes from — or None when no external source reported it (the dimension then
    stays purely native).

    ``revision`` is given only for a single-unit source: a multi-repo rating is fused worst-of
    across units, each with its own revision, and none of them speaks for the fused letter —
    ``units`` carries each. ``analyzed_at`` / ``pulled_at`` are the OLDEST across units: a rating
    is as old as the oldest analysis it stands on.
    """
    for source, measures in (measures_data.get("by_source") or {}).items():
        for measure in measures:
            if measure.get("metric_key") != metric_key:
                continue
            try:
                rating = float(measure.get("value"))
            except (TypeError, ValueError):
                continue
            units = list((measures_data.get("analyses") or {}).get(source) or [])
            return {
                "source": source,
                "rating": _letter(rating),
                "value": round(_clamp01((_RATING_WORST - rating) / (_RATING_WORST - _RATING_BEST)), 3),
                "revision": units[0].get("revision") if len(units) == 1 else None,
                "analyzed_at": _oldest(unit.get("analyzed_at") for unit in units),
                "pulled_at": _oldest(unit.get("pulled_at") for unit in units),
                "current": _rating_current(units, native_heads),
                "units": units,
            }
    return None


def _letter(rating: float) -> str | None:
    """SonarQube's own form of the rating (1.0 = A … 5.0 = E). A rating is not a share: E means
    one blocker anywhere, so rendering it as "0%" told the reader something it never measured."""
    index = round(rating) - 1
    return _RATING_LETTERS[index] if 0 <= index < len(_RATING_LETTERS) else None


def _oldest(values: Iterable[object]) -> str | None:
    known = [str(value) for value in values if value]
    return min(known) if known else None


def _rating_current(units: list[dict[str, Any]], native_heads: dict[str, str]) -> bool | None:
    """False when any unit's analysis is of another commit; True only when every unit's is of the
    native one; otherwise None. A definite difference outweighs a unit that cannot be judged."""
    verdicts = [
        _unit_current(unit.get("revision"), native_heads.get(str(unit.get("scan_unit") or "")))
        for unit in units
    ]
    if not verdicts:
        return None
    if any(verdict is False for verdict in verdicts):
        return False
    if all(verdict is True for verdict in verdicts):
        return True
    return None


def _decided_by(native: float | None, external: dict[str, Any] | None) -> str | None:
    """Which side the worst-of took: the native analysis or the external source (by its id)."""
    if external is None:
        return "native" if native is not None else None
    if native is None or external["value"] < native:
        return str(external["source"])
    return "native"


def _worse(native: float | None, external: float | None) -> float | None:
    """The worse (lower) of the two that were measured; `None` when neither was."""
    measured = [value for value in (native, external) if value is not None]
    return min(measured) if measured else None


def _score_to_color(score: float) -> str:
    if score >= 7.0:
        return "green"
    if score >= 4.0:
        return "yellow"
    return "red"


@dataclass(frozen=True)
class CommitCurrency:
    """Which commit the numbers describe — REPORTED beside the score, never scored.

    ``native_heads`` is `{scan_unit: commit}` of the native L9 scores (empty: not known);
    ``critical_issues_not_current`` counts the external critical findings whose analysis is not
    confirmed to be of that commit.
    """

    native_heads: dict[str, str] = field(default_factory=dict)
    critical_issues_not_current: int = 0


def _compute(
    quality_data: dict[str, Any],
    measures_data: dict[str, Any],
    dsm_data: dict[str, Any],
    critical_issues: int,
    currency: CommitCurrency | None = None,
) -> dict[str, Any]:
    """Pure computation — no I/O, easy to test. ``currency`` changes no number, only `provenance`."""
    currency = currency or CommitCurrency()
    dimensions: dict[str, float | None] = {}
    provenance: dict[str, dict[str, Any]] = {}
    for attribute in ("maintainability", "reliability", "security"):
        native = _iso_overall(quality_data, attribute)
        external = _external_rating(measures_data, _RATING_METRIC[attribute], currency.native_heads)
        dimensions[attribute] = _worse(native, external["value"] if external else None)
        provenance[attribute] = _provenance(native, external)
    dimensions["structure"] = _structure(dsm_data)
    provenance["structure"] = _provenance(dimensions["structure"], None)

    score = _weighted_score(dimensions, critical_issues)
    breakdown: dict[str, Any] = {
        name: None if value is None else round(value, 3) for name, value in dimensions.items()
    }
    breakdown["critical_issues"] = critical_issues
    breakdown["critical_issues_not_current"] = currency.critical_issues_not_current
    return {
        "score": score,
        "color": None if score is None else _score_to_color(score),
        "breakdown": breakdown,
        "provenance": provenance,
    }


def _provenance(native: float | None, external: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "decided_by": _decided_by(native, external),
        "native": None if native is None else round(native, 3),
        "external": external,
    }


def _structure(dsm_data: dict[str, Any]) -> float | None:
    """The share of the packages taking part in a dependency that sit on no cycle.

    It says how much of the project a cycle has caught, not how many edges close it or how long it
    runs. It was `1 - min(cycles / 5, 1)`, zero from the fifth cycle on — Keycloak and a project
    with six small loops both read 0%. A cycle needs packages that depend on each other; with none
    there is nothing to judge.
    """
    labels = dsm_data.get("labels") or []
    if not labels:
        return None
    cyclic = sum(len(group) for group in dsm_data.get("cyclic_groups", []))
    return 1.0 - cyclic / len(labels)


_WEIGHTS = {
    "maintainability": _W_MAINTAINABILITY,
    "reliability": _W_RELIABILITY,
    "security": _W_SECURITY,
    "structure": _W_STRUCTURE,
}


def _weighted_score(dimensions: dict[str, float | None], critical_issues: int) -> float | None:
    """0-10 over the measured dimensions, their weights renormalised; `None` when none was."""
    measured = {name: value for name, value in dimensions.items() if value is not None}
    if not measured:
        return None
    weight = sum(_WEIGHTS[name] for name in measured)
    raw_score = sum(_WEIGHTS[name] * value for name, value in measured.items()) / weight * 10.0
    score = min(max(raw_score, 0.0), 10.0)
    # Critical hard-gate: an open critical issue can't be "green".
    if critical_issues > 0:
        score = min(score, _CRITICAL_GATE_CEILING)
    return round(score, 1)
