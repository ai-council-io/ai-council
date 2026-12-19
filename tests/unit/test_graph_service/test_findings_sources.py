"""Tests for source-first findings/sources domain queries (phase 1.9.a, ADR-040)."""

from __future__ import annotations

from unittest.mock import AsyncMock

from graph_service.domain.quality import (
    GET_FINDINGS_CYPHER,
    KindPage,
    _risk_score,
    get_analysis_sources,
    get_findings,
    get_measures,
    get_problem_kinds,
    get_problems_by_kind,
    get_riskiest_problems,
)

from tests.scale_profile import HEADROOM, LARGEST_FINDINGS_OF_ONE_SOURCE
from tests.unit.grpc_stub_seam import fake_create_stub


async def test_get_findings_groups_by_source_and_severity() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "rule_id": "python:S1", "rule_name": None,
         "severity": "high", "category": "bug", "message": "x",
         "file_path": "a.py", "line": "5"},
        {"source": "sonarqube", "rule_id": "python:S2", "rule_name": None,
         "severity": "low", "category": "code_smell", "message": "y",
         "file_path": "b.py", "line": "9"},
    ])
    out = await get_findings(repo, "proj")
    assert out["total"] == 2
    assert out["by_source"] == {"sonarqube": 2}
    assert out["by_severity"] == {"high": 1, "low": 1}
    assert out["findings"][0]["line"] == 5  # int_or_none coerces the string


async def test_findings_compare_their_own_scan_unit_and_line() -> None:
    for prop in ("revision", "analyzed_at", "scan_unit"):
        assert f"f.{prop} AS {prop}" in GET_FINDINGS_CYPHER

    date = "2026-12-15T10:00:00Z"
    rows = [
        {"origin_scope": "proj", "scan_unit": "web", "revision": "aaa", "analyzed_at": date},
        {"origin_scope": "proj", "scan_unit": "api", "revision": "aaa", "analyzed_at": date},
        {"origin_scope": "proj", "scan_unit": "api"},
        {"origin_scope": "proj", "scan_unit": "unknown", "revision": "aaa"},
        {"origin_scope": "line", "scan_unit": "web", "revision": "aaa"},
        {"origin_scope": "ambiguous", "scan_unit": "web", "revision": "aaa"},
    ]
    volume = HEADROOM * LARGEST_FINDINGS_OF_ONE_SOURCE
    repo = AsyncMock()
    repo.query.side_effect = [rows + [rows[1]] * (volume - len(rows)), [
        {"scope": "proj", "analyzed_heads": '{"web":"aaa","api":"bbb"}'},
        {"scope": "line", "analyzed_heads": '{"web":"ccc"}'},
        {"scope": "ambiguous", "analyzed_heads": '{"web":"aaa"}'},
        {"scope": "ambiguous", "analyzed_heads": '{"web":"ccc"}'},
    ]]

    out = await get_findings(repo, "proj", scopes=["proj", "line", "ambiguous"])

    assert [row["current"] for row in out["findings"][:len(rows)]] == [True, False, None, None, False, None]
    assert out["total"] == volume
    assert out["findings"][-1]["current"] is False
    assert out["findings"][1]["revision"] == "aaa"
    assert out["findings"][1]["analyzed_at"] == date
    assert out["findings"][2]["revision"] is None
    assert repo.query.await_count == 2
    assert repo.query.await_args.kwargs["pids"] == ["ambiguous", "line", "proj"]


async def test_get_analysis_sources_shapes_rows() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source_id": "sonarqube", "name": "SonarQube", "kind": "external",
         "edition": "community", "url": "http://s:9000",
         "covered_languages": '["python", "go"]', "finding_count": 491},
    ])
    out = await get_analysis_sources(repo, "proj")
    assert out["total"] == 1
    source = out["sources"][0]
    assert source["source_id"] == "sonarqube"
    assert source["kind"] == "external"
    assert source["finding_count"] == 491
    assert source["covered_languages"] == ["python", "go"]


async def test_get_analysis_sources_covered_languages_empty_when_absent() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source_id": "ai-council", "name": "AI Council", "kind": "native",
         "edition": None, "url": None, "covered_languages": None, "finding_count": 0},
    ])
    out = await get_analysis_sources(repo, "proj")
    assert out["sources"][0]["covered_languages"] == []


async def test_get_analysis_sources_merges_connected_unpulled_source() -> None:
    # Graph has only the native source (no SonarQube findings pulled yet), but
    # SonarQube IS connected. It must appear so the project can be opted in.
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source_id": "ai-council", "name": "AI Council", "kind": "native",
         "edition": None, "url": None, "covered_languages": None, "finding_count": 0},
    ])
    out = await get_analysis_sources(
        repo, "proj", [{"source_id": "sonarqube", "name": "SonarQube"}],
    )
    by_id = {s["source_id"]: s for s in out["sources"]}
    assert set(by_id) == {"ai-council", "sonarqube"}
    sonar = by_id["sonarqube"]
    assert sonar["kind"] == "external"
    assert sonar["name"] == "SonarQube"
    assert sonar["finding_count"] == 0
    assert sonar["covered_languages"] == []


async def test_get_analysis_sources_does_not_duplicate_already_pulled_source() -> None:
    # SonarQube already produced data (graph node present) AND is connected — the
    # graph row wins (real finding_count), no duplicate stub is appended.
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source_id": "sonarqube", "name": "SonarQube", "kind": "external",
         "edition": "community", "url": "http://s:9000",
         "covered_languages": '["python"]', "finding_count": 42},
    ])
    out = await get_analysis_sources(
        repo, "proj", [{"source_id": "sonarqube", "name": "SonarQube"}],
    )
    sonar_rows = [s for s in out["sources"] if s["source_id"] == "sonarqube"]
    assert len(sonar_rows) == 1
    assert sonar_rows[0]["finding_count"] == 42


async def test_list_connected_external_sources_filters_namespace() -> None:
    from unittest.mock import MagicMock, patch

    from graph_service.domain import quality

    entries = [
        MagicMock(key="analysis_source.sonarqube"),
        MagicMock(key="forge.gitlab.client_id"),   # must be ignored
        MagicMock(key="analysis_source."),          # empty source_id → skipped
    ]
    stub = AsyncMock()
    stub.list_system_config_keys = AsyncMock(return_value=MagicMock(entries=entries))

    with (
        patch.object(
            quality, "create_stub",
            side_effect=fake_create_stub(StateServiceStub=stub),
        ),
        patch.object(quality, "close_channel_safely", new=AsyncMock()),
    ):
        out = await quality.list_connected_external_sources("state:50054")

    assert out == [{"source_id": "sonarqube", "name": "SonarQube"}]


async def test_list_connected_external_sources_best_effort_on_failure() -> None:
    from unittest.mock import patch

    from graph_service.domain import quality

    stub = AsyncMock()
    stub.list_system_config_keys = AsyncMock(side_effect=Exception("state down"))
    with (
        patch.object(
            quality, "create_stub",
            side_effect=fake_create_stub(StateServiceStub=stub),
        ),
        patch.object(quality, "close_channel_safely", new=AsyncMock()),
    ):
        out = await quality.list_connected_external_sources("state:50054")
    assert out == []  # never raises — merge is simply skipped


async def test_get_measures_groups_project_level_by_source() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "coverage", "value": "73.5", "unit": None},
        {"source": "sonarqube", "metric_key": "ncloc", "value": "12000", "unit": None},
    ])
    out = await get_measures(repo, "proj")
    assert out["total"] == 2
    assert list(out["by_source"]) == ["sonarqube"]
    metrics = {m["metric_key"]: m["value"] for m in out["by_source"]["sonarqube"]}
    assert metrics == {"coverage": "73.5", "ncloc": "12000"}


# --- multi-unit project-level measures (ADR-046 per-repo scan units) ---------
# Each repo unit stores its OWN root measures (`file_path=NULL, scan_unit=<repo>`);
# the read side fuses them honestly per phase 2.2.b.1 + phase 9: ratings worst-of, counts
# summed, ratios (not honestly aggregatable without the engine) omitted.


async def test_get_measures_fuses_multi_unit_ratings_worst_of() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "security_rating", "value": "3.0",
         "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "security_rating", "value": "5.0",
         "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    rows = out["by_source"]["sonarqube"]
    assert len(rows) == 1
    assert rows[0]["metric_key"] == "security_rating"
    assert rows[0]["value"] == "5.0"  # the WORST repo governs (phase 9 worst-of)


async def test_get_measures_sums_multi_unit_counts() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "ncloc", "value": "100",
         "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "ncloc", "value": "250",
         "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    rows = out["by_source"]["sonarqube"]
    assert [(r["metric_key"], r["value"]) for r in rows] == [("ncloc", "350")]


async def test_get_measures_omits_ratios_it_cannot_honestly_aggregate() -> None:
    # coverage across two repos is NOT a mean of the two percentages (phase 2.2.b.1:
    # ratios are computed by the engine, never naively fusable) — omit rather
    # than lie.
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "coverage", "value": "80.0",
         "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "coverage", "value": "10.0",
         "unit": None, "scan_unit": "web"},
        {"source": "sonarqube", "metric_key": "ncloc", "value": "5",
         "unit": None, "scan_unit": "api"},
    ])
    out = await get_measures(repo, "proj")
    metrics = {m["metric_key"] for m in out["by_source"]["sonarqube"]}
    assert metrics == {"ncloc"}


async def test_get_measures_single_unit_rows_pass_through_unchanged() -> None:
    # A single-repo (or legacy) project keeps every metric verbatim, ratios
    # included — there is nothing to fuse.
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "coverage", "value": "73.5",
         "unit": None, "scan_unit": ""},
        {"source": "sonarqube", "metric_key": "security_rating", "value": "4.0",
         "unit": None, "scan_unit": ""},
    ])
    out = await get_measures(repo, "proj")
    metrics = {m["metric_key"]: m["value"] for m in out["by_source"]["sonarqube"]}
    assert metrics == {"coverage": "73.5", "security_rating": "4.0"}


# --- unified problems (native + external, phase 5.1) -----------------------------


async def test_get_problem_kinds_unifies_sources() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"kind": "python:S2068", "label": "Hard-coded credentials", "source": "sonarqube",
         "category": "vulnerability", "total": 3, "critical": 1, "high": 0, "medium": 2, "low": 0},
        {"kind": "god_class", "label": "god_class", "source": "ai-council",
         "category": "architecture", "total": 9, "critical": 0, "high": 9, "medium": 0, "low": 0},
    ])
    out = await get_problem_kinds(repo, "proj")
    assert out["total"] == 2
    # one ranked list — native and external kinds side by side, source is metadata
    assert {k["kind"] for k in out["kinds"]} == {"python:S2068", "god_class"}
    sonar = next(k for k in out["kinds"] if k["kind"] == "python:S2068")
    assert sonar["category"] == "vulnerability"
    assert sonar["by_severity"]["critical"] == 1
    assert out["by_source"] == {"sonarqube": 3, "ai-council": 9}


async def test_get_problems_by_kind_returns_unified_problems() -> None:
    repo = AsyncMock()
    # One row, as the query returns it: the kind's count and the page (shape pinned by
    # test_a_kind_page_counts_every_problem.py).
    repo.query = AsyncMock(return_value=[{"total": 1, "base_total": 1, "page": [
        {"source": "sonarqube", "severity": "critical", "message": "secret here",
         "file_path": "a.py", "line": "18", "rule": "python:S2068", "entities": [],
         "package": "proj::python_package/pkg", "blast_radius": 3},
    ]}])
    out = await get_problems_by_kind(repo, "proj", KindPage("python:S2068"))
    assert out["kind"] == "python:S2068"
    assert out["total"] == 1
    p = out["problems"][0]
    assert p["source"] == "sonarqube"
    assert p["severity"] == "critical"
    assert p["line"] == 18  # coerced from string
    assert p["file_path"] == "a.py"
    # blast-radius + risk are carried per problem (phase 5.3)
    assert p["blast_radius"] == 3
    assert p["risk_score"] == 16  # critical(4) * (3 + 1)


# --- risk-ranked problems (phase 5.3) --------------------------------------------


def test_risk_score_severity_times_blast() -> None:
    # severity weights: critical=4, high=3, medium=2, low=1; unknown -> 2
    assert _risk_score("high", 19) == 60  # 3 * 20
    assert _risk_score("critical", 0) == 4  # isolated critical = quick fix
    assert _risk_score("medium", 19) == 40  # widely-depended medium outranks it
    assert _risk_score("weird", 0) == 2  # unknown severity -> medium weight


async def test_get_riskiest_problems_returns_hotspots_and_caps_limit() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"file": "core/common.py", "package": "proj::python_package/core",
         "blast": 19, "problem_count": 12, "risk_score": 540,
         "crit": 0, "high": 1, "medium": 10, "low": 1,
         "problems": [
             {"kind": "python:S3776", "source": "sonarqube", "severity": "high",
              "message": "too complex", "line": "162", "rule": "python:S3776"},
             {"kind": "long_method", "source": "ai-council", "severity": "medium",
              "message": "long", "line": None, "rule": "long_method"},
         ]},
        {"file": "svc/servicer.py", "package": "proj::python_package/svc",
         "blast": 0, "problem_count": 1, "risk_score": 3,
         "crit": 0, "high": 1, "medium": 0, "low": 0,
         "problems": [
             {"kind": "god_class", "source": "ai-council", "severity": "high",
              "message": "god class", "line": None, "rule": "god_class"},
         ]},
    ])
    out = await get_riskiest_problems(repo, "proj", limit=999)
    # limit is clamped to 100 and forwarded as a Cypher param
    assert repo.query.await_args.kwargs["limit"] == 100
    assert out["limit"] == 100
    assert out["total"] == 2
    # distinct refactor targets, worst-first
    top = out["hotspots"][0]
    assert top["file_path"] == "core/common.py"
    assert top["risk_score"] == 540
    assert top["blast_radius"] == 19
    assert top["problem_count"] == 12
    assert top["by_severity"] == {"critical": 0, "high": 1, "medium": 10, "low": 1}
    # a target's problems are unified across sources, with coerced line ints
    assert {p["source"] for p in top["problems"]} == {"sonarqube", "ai-council"}
    assert top["problems"][0]["line"] == 162


# ---------------------------------------------------------------------------
# language distribution: a metric that is a breakdown, not a number
# ---------------------------------------------------------------------------
#
# `ncloc_language_distribution` arrives as `js=13;py=15` — the only measure this
# project pulls that is not a number. It exists so the product can answer "which
# languages did the external scanner actually SEE", a question nothing else can
# answer: on 2026-08-22 SonarQube's JS/TS analyzer had silently stopped running
# on every scan, and no surface anywhere showed it.
#
# Fusion must therefore SUM it per language, exactly as it already sums the
# `ncloc` this breaks down. Dropping it (the pre-existing behaviour for anything
# non-numeric) would make the breakdown vanish on multi-repo projects — which is
# the same shape of silence the metric was added to end.


async def test_language_distribution_is_summed_per_language_across_repos() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "js=13;py=15", "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "java=100;js=5", "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    rows = {r["metric_key"]: r["value"] for r in out["by_source"]["sonarqube"]}
    assert rows["ncloc_language_distribution"] == "java=100;js=18;py=15", (
        "the breakdown of a summed volume must be summed too — and ordered, so "
        "two runs over the same data render identically"
    )


async def test_language_distribution_survives_a_single_repo_verbatim() -> None:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "js=13;py=15", "unit": None, "scan_unit": ""},
    ])
    out = await get_measures(repo, "proj")
    rows = {r["metric_key"]: r["value"] for r in out["by_source"]["sonarqube"]}
    assert rows["ncloc_language_distribution"] == "js=13;py=15"


async def test_an_unparsable_distribution_is_omitted_not_guessed() -> None:
    """A shape we do not understand is still not fusable — omit, never invent."""
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "js=13;py=15", "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "totally-not-a-distribution", "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    metrics = {m["metric_key"] for rows in out["by_source"].values() for m in rows}
    assert "ncloc_language_distribution" not in metrics


async def test_other_non_numeric_metrics_are_still_dropped() -> None:
    """Only the distribution learned a rule — nothing else silently changed."""
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "some_future_text_metric",
         "value": "a=1;b=2", "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "some_future_text_metric",
         "value": "a=3", "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    # Dropping the only metric leaves the source out entirely, so read the whole
    # envelope rather than a key that need not exist.
    metrics = {m["metric_key"] for rows in out["by_source"].values() for m in rows}
    assert "some_future_text_metric" not in metrics


async def test_a_partly_readable_distribution_is_refused_whole() -> None:
    """Half a breakdown is worse than none: it looks complete and is not.

    The dangerous input is not gibberish — that fails on its own. It is a value
    that parses in PART (`js=13;garbage;py=15`). Skipping the piece we cannot
    read would publish a breakdown missing a language, which is exactly the
    silence this measure exists to end.
    """
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "js=13;garbage;py=15", "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "java=100", "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    metrics = {m["metric_key"] for rows in out["by_source"].values() for m in rows}
    assert "ncloc_language_distribution" not in metrics


async def test_a_distribution_with_a_non_numeric_count_is_refused_whole() -> None:
    """`js=many` is a shape we do not understand — refuse, never read around it."""
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "js=many;py=15", "unit": None, "scan_unit": "api"},
        {"source": "sonarqube", "metric_key": "ncloc_language_distribution",
         "value": "java=100", "unit": None, "scan_unit": "web"},
    ])
    out = await get_measures(repo, "proj")
    metrics = {m["metric_key"] for rows in out["by_source"].values() for m in rows}
    assert "ncloc_language_distribution" not in metrics
