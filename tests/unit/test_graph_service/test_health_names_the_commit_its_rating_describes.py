"""Each health dimension says who decided it, in that source's own form, and whether it describes this code.

Measured on ai_council, 2026-10-21 (`knowledge/note/ae14d274093141b3b791dcc22e2041e7`): Reliability
and Security read 0% because SonarQube's ratings were E — from a scan pulled on 2026-08-21 by an
instance that no longer existed. The native reliability that morning was 0.62. Nothing in the
answer said which source set the number, that "0%" was a LETTER (E: one blocker anywhere), or that
the letter described code two months old.

The owner's decision the same day: the worst-of fusion and the score stay as they are; the
breakdown gains `provenance` — per dimension the source that decided it, the native value, the
external rating as its letter with the revision and date of its analysis, and `current`:

    True    every unit's revision is the commit the native scores were computed from
    False   at least one unit's revision differs
    None    something needed for the comparison is missing — never read as current

Inputs are produced by graph-service's own readers (`get_measures`, `_parse_quality_rows`) over
rows shaped by the Cypher projections, which are pinned to ask for the fields read here.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain import health_score
from graph_service.domain.health_score import (
    CRITICAL_CURRENCY_CYPHER,
    NATIVE_HEADS_CYPHER,
    CommitCurrency,
    _compute,
    get_health_score,
)
from graph_service.domain.quality import GET_MEASURES_CYPHER, _parse_quality_rows, get_measures

_SHA = "4eafac398ff8b1c2d3e4f5a6b7c8d9e0f1a2b3c4"
_OLD = "0123456789abcdef0123456789abcdef01234567"
_DSM = {"labels": ["a", "b"], "cyclic_groups": []}


def _quality(**overall: float | None) -> dict[str, Any]:
    return {"quality_scores": _parse_quality_rows([
        {"attribute": name, "sub_attribute": "overall", "score": score, "evidence": "{}"}
        for name, score in overall.items()
    ])}


def _rating_rows(value: str, *units: tuple[str, str | None]) -> list[dict[str, Any]]:
    """Root measure rows as GET_MEASURES_CYPHER projects them, one per scan unit."""
    return [
        {"source": "sonarqube", "metric_key": "reliability_rating", "value": value, "unit": None,
         "scan_unit": unit, "revision": revision, "analyzed_at": "2026-10-21T15:40:02+0000",
         "pulled_at": "2026-10-21T15:41:00Z"}
        for unit, revision in units
    ]


async def _measures(rows: list[dict[str, Any]]) -> dict[str, Any]:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=rows)
    return await get_measures(repo, "p")


def _reliability(result: dict[str, Any]) -> dict[str, Any]:
    return result["provenance"]["reliability"]


# ---------------------------------------------------------------------------
# The readers ask the store for what they read
# ---------------------------------------------------------------------------


def test_the_projections_ask_for_the_fields_the_comparison_reads() -> None:
    for field in ("AS revision", "AS analyzed_at", "AS pulled_at", "AS scan_unit"):
        assert field in GET_MEASURES_CYPHER, f"get_measures would hand the health score no {field}"
    assert "analyzed_heads" in NATIVE_HEADS_CYPHER
    for field in ("AS unit", "AS revision"):
        assert field in CRITICAL_CURRENCY_CYPHER


async def test_measures_name_each_unit_s_analysis() -> None:
    measures = await _measures(_rating_rows("5.0", ("api", _SHA), ("web", None)))

    assert measures["analyses"]["sonarqube"] == [
        {"scan_unit": "api", "revision": _SHA, "analyzed_at": "2026-10-21T15:40:02+0000",
         "pulled_at": "2026-10-21T15:41:00Z"},
        {"scan_unit": "web", "revision": None, "analyzed_at": "2026-10-21T15:40:02+0000",
         "pulled_at": "2026-10-21T15:41:00Z"},
    ]


# ---------------------------------------------------------------------------
# Who decided, in which form
# ---------------------------------------------------------------------------


async def test_a_rating_worse_than_the_native_score_decides_and_is_a_letter() -> None:
    result = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("5.0", ("api", _SHA))), _DSM, 0,
        CommitCurrency({"api": _SHA}),
    )

    provenance = _reliability(result)
    assert provenance["decided_by"] == "sonarqube"
    assert provenance["native"] == 0.62
    assert provenance["external"]["rating"] == "E"
    assert provenance["external"]["source"] == "sonarqube"
    assert result["breakdown"]["reliability"] == 0.0, "the fusion itself is unchanged"


async def test_a_native_score_worse_than_the_rating_decides() -> None:
    result = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("1.0", ("api", _SHA))), _DSM, 0,
        CommitCurrency({"api": _SHA}),
    )

    provenance = _reliability(result)
    assert provenance["decided_by"] == "native"
    assert provenance["external"]["rating"] == "A"


def test_a_dimension_nothing_external_measures_is_decided_natively() -> None:
    result = _compute(_quality(reliability=0.62), {"by_source": {}}, _DSM, 0, CommitCurrency({}))

    assert _reliability(result) == {"decided_by": "native", "native": 0.62, "external": None}
    assert result["provenance"]["structure"] == {"decided_by": "native", "native": 1.0, "external": None}


async def test_security_with_no_native_measure_is_decided_by_the_rating_alone() -> None:
    rows = [{**row, "metric_key": "security_rating"} for row in _rating_rows("5.0", ("api", _SHA))]

    result = _compute(_quality(security=None), await _measures(rows), _DSM, 0, CommitCurrency({"api": _SHA}))

    security = result["provenance"]["security"]
    assert security["decided_by"] == "sonarqube"
    assert security["native"] is None


def test_nothing_measured_is_decided_by_nobody() -> None:
    result = _compute(_quality(security=None), {"by_source": {}}, _DSM, 0, CommitCurrency({}))

    assert result["provenance"]["security"] == {"decided_by": None, "native": None, "external": None}


# ---------------------------------------------------------------------------
# Whether it describes this code — three states, never a guess
# ---------------------------------------------------------------------------


async def test_a_rating_of_the_native_commit_is_current() -> None:
    result = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("5.0", ("api", _SHA))), _DSM, 0,
        CommitCurrency({"api": _SHA}),
    )

    external = _reliability(result)["external"]
    assert external["current"] is True
    assert external["revision"] == _SHA
    assert external["analyzed_at"] == "2026-10-21T15:40:02+0000"


async def test_a_rating_of_another_commit_is_not_current_and_still_counts() -> None:
    """The owner kept the stale rating in the score; it is marked, not removed."""
    stale = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("5.0", ("api", _OLD))), _DSM, 0,
        CommitCurrency({"api": _SHA}),
    )
    current = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("5.0", ("api", _SHA))), _DSM, 0,
        CommitCurrency({"api": _SHA}),
    )

    assert _reliability(stale)["external"]["current"] is False
    assert stale["score"] == current["score"]
    assert stale["breakdown"] == current["breakdown"]


async def test_a_rating_that_names_no_revision_is_unknown_not_current() -> None:
    """The ai_council case on 2026-10-21: data pulled before revisions were recorded."""
    result = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("5.0", ("api", None))), _DSM, 0,
        CommitCurrency({"api": _SHA}),
    )

    external = _reliability(result)["external"]
    assert external["current"] is None
    assert external["revision"] is None
    assert external["pulled_at"] == "2026-10-21T15:41:00Z", "the date Council has is still shown"


async def test_native_scores_with_no_commit_make_every_rating_unknown() -> None:
    result = _compute(
        _quality(reliability=0.62), await _measures(_rating_rows("5.0", ("api", _SHA))), _DSM, 0,
        CommitCurrency({}),
    )

    assert _reliability(result)["external"]["current"] is None


async def test_one_stale_unit_makes_a_multi_repo_rating_not_current() -> None:
    measures = await _measures(_rating_rows("5.0", ("api", _SHA), ("web", _OLD)))

    result = _compute(
        _quality(reliability=0.62), measures, _DSM, 0, CommitCurrency({"api": _SHA, "web": _SHA}),
    )

    external = _reliability(result)["external"]
    assert external["current"] is False
    assert external["revision"] is None, "two units have two revisions; none speaks for both"
    assert [unit["scan_unit"] for unit in external["units"]] == ["api", "web"]


async def test_a_stale_unit_outweighs_an_unknown_one() -> None:
    """A definite difference is a fact even where another unit cannot be judged."""
    measures = await _measures(_rating_rows("5.0", ("api", None), ("web", _OLD)))

    result = _compute(
        _quality(reliability=0.62), measures, _DSM, 0, CommitCurrency({"api": _SHA, "web": _SHA}),
    )

    assert _reliability(result)["external"]["current"] is False


# ---------------------------------------------------------------------------
# The live read: native heads and the critical issues of a scan not of this commit
# ---------------------------------------------------------------------------


class _Repo:
    """Answers the health score's own queries; the measures go through the real reader."""

    def __init__(self, *, heads: list[str | None], criticals: list[dict[str, Any]],
                 measures: list[dict[str, Any]]) -> None:
        self._heads, self._criticals, self._measures = heads, criticals, measures

    async def query(self, cypher: str, **_: Any) -> list[dict[str, Any]]:
        if cypher == NATIVE_HEADS_CYPHER:
            return [{"analyzed_heads": heads} for heads in self._heads]
        if cypher == CRITICAL_CURRENCY_CYPHER:
            return self._criticals
        if cypher == GET_MEASURES_CYPHER:
            return self._measures
        if cypher == health_score.CRITICAL_ISSUES_CYPHER:
            return [{"critical": sum(row["n"] for row in self._criticals)}]
        raise AssertionError(f"unexpected query: {cypher[:80]}")


@pytest.fixture
def _no_dsm_or_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _dsm(*_: Any, **__: Any) -> dict[str, Any]:
        return _DSM

    async def _scores(*_: Any) -> dict[str, Any]:
        return _quality(reliability=0.62)

    monkeypatch.setattr(health_score.dependencies, "get_dsm", _dsm)
    monkeypatch.setattr(health_score.quality, "get_quality_scores", _scores)


@pytest.mark.usefixtures("_no_dsm_or_quality")
async def test_the_live_read_compares_against_the_heads_the_quality_nodes_carry() -> None:
    repo = _Repo(
        heads=[f'{{"api": "{_SHA}"}}'],
        criticals=[
            {"unit": "api", "revision": _SHA, "n": 2},
            {"unit": "api", "revision": _OLD, "n": 3},
            {"unit": "api", "revision": None, "n": 4},
        ],
        measures=_rating_rows("5.0", ("api", _SHA)),
    )

    result = await get_health_score(repo, "p")  # type: ignore[arg-type]

    assert _reliability(result)["external"]["current"] is True
    assert result["breakdown"]["critical_issues"] == 9
    assert result["breakdown"]["critical_issues_not_current"] == 7, (
        "a critical finding of another commit, or of no known commit, is not confirmed current"
    )


@pytest.mark.usefixtures("_no_dsm_or_quality")
async def test_quality_nodes_that_disagree_about_their_commit_name_none() -> None:
    """A node left from an older run carrying another commit makes the native commit ambiguous —
    which is unknown, not whichever row the store returned first."""
    repo = _Repo(
        heads=[f'{{"api": "{_SHA}"}}', f'{{"api": "{_OLD}"}}'],
        criticals=[],
        measures=_rating_rows("5.0", ("api", _SHA)),
    )

    result = await get_health_score(repo, "p")  # type: ignore[arg-type]

    assert _reliability(result)["external"]["current"] is None
