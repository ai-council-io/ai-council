"""Tests for the generic external-analysis activities (phase 1.9.b, ADR-040).

Covers the source-first activity rename (``run_external_analysis``) and the
per-project selection activity (``get_enabled_external_sources``).

The source is scripted by the test (`_scripted_source`): the open build runs no external source.
SonarQube's own pull through the same activity is
tested with the paid build.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from ai_council_plugins.providers import Finding, Measure
from ai_council_plugins.providers.types import FindingCategory, Severity
from ai_council_shared.analysis_contract import ExternalAnalysisInput, ExternalSourceSelectionInput
from analysis_worker.activities.external_analysis import (
    apply_path_exclusions,
    get_enabled_external_sources,
    resolve_analysis_sources,
    run_external_analysis,
)
from analysis_worker.config import SourceConfig, settings
from analysis_worker.external_source_table import (
    ExternalSource,
    PullResult,
    ScanPlan,
    ScanRequest,
    SourceTable,
    table_with,
)

from tests.unit.test_analysis_worker.external_source_stand_in import STAND_IN, StandInProvider

_MODULE = "analysis_worker.activities.external_analysis"


def _finding(file_path: str | None) -> Finding:
    return Finding(
        source=STAND_IN, rule_id="python:S1", severity=Severity.HIGH,
        category=FindingCategory.BUG, message="x", file_path=file_path,
    )


def _measure(file_path: str | None, metric_key: str = "ncloc", value: str = "42") -> Measure:
    return Measure(
        source=STAND_IN, metric_key=metric_key, value=value, file_path=file_path,
    )


async def _scripted_pull(source: SourceConfig, project_key: str) -> PullResult:
    """One finding and one per-file measure under src/, one project-level measure."""
    return [_finding("src/a.py")], [_measure("src/a.py", value="10"), _measure(None, "coverage", "80.0")], ("python",)


async def _no_probe(url: str, **_kw: object) -> object:
    raise AssertionError("the activity does not probe")


_scripted_source = ExternalSource(
    source_id=STAND_IN, provider=StandInProvider, pull=_scripted_pull, probe=_no_probe)  # type: ignore[arg-type]
_SOURCES = table_with((), (_scripted_source,))


async def _run(
    project_id: str, source_id: str, project_key: str = "",
    path_prefix: str = "", known_units: list[str] | None = None,
) -> dict[str, object]:
    return await run_external_analysis(ExternalAnalysisInput(
        project_id=project_id, source_id=source_id, project_key=project_key,
        path_prefix=path_prefix, known_units=known_units), _SOURCES)


async def _select(
    project_id: str, project_path: str = "", repo_dirs: list[str] | None = None,
) -> list[dict[str, str]]:
    return await get_enabled_external_sources(ExternalSourceSelectionInput(
        project_id=project_id, project_path=project_path, repo_dirs=repo_dirs or []), _SOURCES)


@pytest.fixture(autouse=True)
def _no_runtime_sources(monkeypatch):
    """Default: no UI/system_config connection → fall back to env analysis_sources.

    Keeps activity tests off a real state-service; the runtime-resolution path is
    covered explicitly below.
    """
    async def _empty(_sources: object) -> list:
        return []

    monkeypatch.setattr(f"{_MODULE}._fetch_runtime_sources", _empty)


@pytest.fixture(autouse=True)
def _no_smell_exclusions(monkeypatch):
    """Default: the project excludes nothing — keeps tests off state-service."""
    async def _none(project_id: str) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(f"{_MODULE}.fetch_smell_exclusions", _none)


# --- apply_path_exclusions ------------------------------------------------


class TestApplyPathExclusions:
    """The pull side of the per-project path suppression (ADR-035)."""

    def test_no_patterns_keeps_everything(self) -> None:
        findings = [_finding("src/a.py"), _finding("vendor/b.py")]
        assert apply_path_exclusions(findings, (), "") == findings

    def test_excluded_path_is_dropped(self) -> None:
        kept = apply_path_exclusions(
            [_finding("src/a.py"), _finding("vendor/b.py")], ("vendor",), "")
        assert [f.file_path for f in kept] == ["src/a.py"]

    def test_pattern_is_repo_relative_under_a_scan_unit(self) -> None:
        # The operator writes "tests/reference"; the finding path is already
        # prefixed with the repo. Anchored against the container root alone
        # this pattern would match nothing (ADR-046).
        kept = apply_path_exclusions(
            [_finding("web/tests/reference/f.py"), _finding("web/src/a.py")],
            ("tests/reference",), "web")
        assert [f.file_path for f in kept] == ["web/src/a.py"]

    def test_other_units_are_untouched(self) -> None:
        # Each pull filters only its own unit's batch, so a sibling repo's path
        # must not be swept up by this unit's base.
        kept = apply_path_exclusions(
            [_finding("api/tests/reference/f.py")], ("tests/reference",), "web")
        assert len(kept) == 1

    def test_project_level_finding_without_a_file_is_kept(self) -> None:
        # No path to judge it by — excluding it would be a guess.
        kept = apply_path_exclusions([_finding(None)], ("vendor",), "")
        assert len(kept) == 1

    def test_per_file_measures_under_an_excluded_path_are_dropped(self) -> None:
        """An excluded tree must not reach the quality views through its
        METRICS either — and per-file measures are the bulk of a large pull
        (2026-07-24: ~13.5k files pulled for a project that had disowned two
        vendor trees)."""
        kept = apply_path_exclusions(
            [_measure("src/a.py"), _measure("vendor/b.py")], ("vendor",), "")
        assert [m.file_path for m in kept] == ["src/a.py"]

    def test_project_level_measure_is_never_dropped(self) -> None:
        """Aggregate metrics come from the source's ROOT component and have no
        file path; dropping them would leave the project with no metrics."""
        kept = apply_path_exclusions([_measure(None)], ("vendor",), "")
        assert len(kept) == 1

    def test_measures_honour_the_scan_unit_base(self) -> None:
        kept = apply_path_exclusions(
            [_measure("web/tests/reference/f.py"), _measure("web/src/a.py")],
            ("tests/reference",), "web")
        assert [m.file_path for m in kept] == ["web/src/a.py"]


# --- run_external_analysis -------------------------------------------------


async def test_activity_skips_when_source_not_configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "analysis_sources", [])
    out = await _run("proj-id", STAND_IN)
    assert out["skipped"] is True
    assert out["findings"] == 0


async def test_activity_raises_for_configured_source_without_puller(
    monkeypatch,
) -> None:
    # Configured + connectable, but this build's table has no row for this id.
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id="semgrep", url="http://s", token="t", enabled=True)],
    )
    with pytest.raises(ValueError, match="is not part of this build of AI Council"):
        await _run("proj-id", "semgrep", project_key="k")


async def test_activity_pulls_and_stores_when_configured(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True)],
    )
    stored: dict[str, Any] = {}

    async def _fake_store(project_id, source, findings, measures,
                          scan_unit="", known_units=None):
        stored["source_id"] = source.source_id
        stored["findings"] = findings
        stored["covered_languages"] = source.covered_languages
        return 7, 3

    monkeypatch.setattr(f"{_MODULE}.store_external_findings", _fake_store)

    out = await _run("proj-id", STAND_IN, project_key="proj")
    assert out["skipped"] is False
    assert out["findings"] == 1  # counts, not serialized payloads
    assert out["measures"] == 2  # per-file ncloc + project-level coverage
    assert out["nodes"] == 7
    assert out["edges"] == 3
    assert stored["source_id"] == STAND_IN
    assert stored["findings"][0].source == STAND_IN
    # the languages the pull reported are attached to the source
    assert stored["covered_languages"] == ("python",)


async def test_activity_drops_findings_and_file_measures_under_an_excluded_path(
    monkeypatch,
) -> None:
    # The pull still happens (a pull-only connection has no scan exclusions to
    # lean on), but NOTHING under the excluded path lands: neither its findings
    # nor its per-file metrics. The source's project-level measures survive —
    # they describe the project, not the excluded file.
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True)],
    )

    async def _excluded(project_id: str) -> tuple[str, ...]:
        return ("src",)

    monkeypatch.setattr(f"{_MODULE}.fetch_smell_exclusions", _excluded)
    stored: dict[str, Any] = {}

    async def _fake_store(project_id, source, findings, measures,
                          scan_unit="", known_units=None):
        stored["findings"] = findings
        stored["measures"] = measures
        return 0, 0

    monkeypatch.setattr(f"{_MODULE}.store_external_findings", _fake_store)

    out = await _run("proj-id", STAND_IN, project_key="proj")
    assert stored["findings"] == []
    assert out["findings"] == 0
    # src/a.py's ncloc is gone with the rest of src/; the project-level
    # coverage (no file_path) stays.
    assert [m.metric_key for m in stored["measures"]] == ["coverage"]
    assert out["measures"] == 1


def _wire_pull(monkeypatch) -> dict[str, Any]:
    """Configured source + the scripted pull; returns the store-call capture."""
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True)],
    )
    stored: dict[str, Any] = {}

    async def _fake_store(project_id, source, findings, measures,
                          scan_unit="", known_units=None):
        stored["findings"] = findings
        stored["measures"] = measures
        stored["scan_unit"] = scan_unit
        stored["known_units"] = known_units
        return 1, 1

    monkeypatch.setattr(f"{_MODULE}.store_external_findings", _fake_store)
    return stored


async def test_activity_passes_unit_scope_to_store(monkeypatch) -> None:
    # ADR-046 per-repo unit: the store must learn WHICH unit this pull is and
    # which units exist this run, so its cleanup can't cross-delete siblings.
    stored = _wire_pull(monkeypatch)
    await _run(
        "proj-id", STAND_IN, project_key="base-api",
        path_prefix="api", known_units=["api", "web"])
    assert stored["scan_unit"] == "api"
    assert stored["known_units"] == ["api", "web"]
    # The repo-name path prefix still lands on every located finding/measure.
    assert all(f.file_path.startswith("api/") for f in stored["findings"]
               if f.file_path)


async def test_activity_defaults_known_units_to_own_unit(monkeypatch) -> None:
    # Legacy call shape (no known_units): the unit set is just this unit — for a
    # single-root project that reproduces the old full-source replace exactly.
    stored = _wire_pull(monkeypatch)
    await _run("proj-id", STAND_IN, project_key="base")
    assert stored["scan_unit"] == ""
    assert stored["known_units"] == [""]


# --- get_enabled_external_sources ------------------------------------------


class _FakeProject:
    def __init__(
        self, name: str, settings_json: str, languages: list[str] | None = None,
    ) -> None:
        self.name = name
        self.settings_json = settings_json
        self.languages = languages or []


async def test_selection_returns_enabled_source_with_resolved_key(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True)],
    )

    async def _fake_fetch(project_id: str):
        return _FakeProject(
            "my-proj",
            json.dumps({"analysis_sources": {STAND_IN: {"enabled": True}}}),
        )

    monkeypatch.setattr(f"{_MODULE}._fetch_project", _fake_fetch)
    out = await _select("pid")
    assert len(out) == 1
    assert out[0]["source_id"] == STAND_IN
    assert out[0]["project_key"] == "my-proj"
    assert out[0]["scan"] == "false"


class _RecordingPlanner:
    """A source's scan plan that records what the activity told it."""

    def __init__(self) -> None:
        self.requests: list[ScanRequest] = []

    def __call__(self, request: ScanRequest) -> ScanPlan:
        self.requests.append(request)
        return ScanPlan(route={"queue": "q-stand-in", "activity": "scan_stand_in"}, language="py")


def _scanning_stand_in(monkeypatch, *, scan_self: bool = True) -> tuple[SourceTable, _RecordingPlanner]:
    """The stand-in source with a scan plan, connected as one AI Council scans itself."""
    planner = _RecordingPlanner()
    table = table_with((), (replace(_scripted_source, plan_scan=planner),))
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True, scan_self=scan_self)],
    )

    async def _fake_fetch(project_id: str):
        return _FakeProject(
            "app",
            json.dumps({"analysis_sources": {STAND_IN: {
                "enabled": True, "build_command": "make", "scan_exclusions": "docs/**"}}}),
            languages=["csharp", "python"],
        )

    monkeypatch.setattr(f"{_MODULE}._fetch_project", _fake_fetch)
    return table, planner


async def test_a_source_that_scans_plans_its_scan_from_what_the_activity_read(
    monkeypatch, tmp_path,
) -> None:
    # Only the trees that exist reach the plan: a row may read "nothing there" only
    # from a tree it was given.
    (tmp_path / "alpha").mkdir()
    table, planner = _scanning_stand_in(monkeypatch)
    out = await get_enabled_external_sources(ExternalSourceSelectionInput(
        project_id="pid", project_path=str(tmp_path), repo_dirs=["alpha", "not-cloned"]), table)
    assert planner.requests == [ScanRequest(
        languages=("csharp", "python"), roots=(tmp_path / "alpha",),
        build_command="make", scan_exclusions="docs/**")]
    assert out[0]["scan"] == "true"
    assert json.loads(out[0]["scan_route"]) == {"queue": "q-stand-in", "activity": "scan_stand_in"}
    assert out[0]["language"] == "py"


async def test_a_selection_without_a_tree_plans_with_no_roots(monkeypatch) -> None:
    table, planner = _scanning_stand_in(monkeypatch)
    await get_enabled_external_sources(ExternalSourceSelectionInput(project_id="pid"), table)
    assert planner.requests[0].roots == ()


async def test_a_pull_only_connection_is_not_planned(monkeypatch) -> None:
    table, planner = _scanning_stand_in(monkeypatch, scan_self=False)
    out = await get_enabled_external_sources(ExternalSourceSelectionInput(project_id="pid"), table)
    assert planner.requests == []
    assert out[0]["scan"] == "false"


async def test_a_scan_the_build_cannot_plan_is_pulled_only(monkeypatch, caplog) -> None:
    # The connection asks for a scan, but this build's row has no plan for it.
    _, _ = _scanning_stand_in(monkeypatch)
    with caplog.at_level("WARNING", logger=_MODULE):
        out = await _select("pid")
    assert out[0]["scan"] == "false"
    assert "scan_route" not in out[0]
    assert "cannot scan for it" in caplog.text


async def test_selection_empty_when_not_opted_in(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True)],
    )

    async def _fake_fetch(project_id: str):
        return _FakeProject("my-proj", "{}")  # no per-project opt-in

    monkeypatch.setattr(f"{_MODULE}._fetch_project", _fake_fetch)
    assert await _select("pid") == []


async def test_selection_empty_when_project_missing(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://s:9000", token="t",
                      enabled=True)],
    )

    async def _fake_fetch(project_id: str):
        return None

    monkeypatch.setattr(f"{_MODULE}._fetch_project", _fake_fetch)
    assert await _select("pid") == []


# --- resolve_analysis_sources (runtime system_config vs env, phase 4.1) ----------


async def test_resolve_prefers_runtime_over_env(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://env", token="env-t",
                      enabled=True)],
    )

    async def _runtime(_sources: object) -> list:
        return [SourceConfig(source_id=STAND_IN, url="http://ui", token="ui-t",
                             enabled=True)]

    monkeypatch.setattr(f"{_MODULE}._fetch_runtime_sources", _runtime)
    resolved = await resolve_analysis_sources(_SOURCES)
    assert [s.url for s in resolved] == ["http://ui"]  # UI/system_config wins


async def test_resolve_falls_back_to_env_when_no_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "analysis_sources",
        [SourceConfig(source_id=STAND_IN, url="http://env", token="env-t",
                      enabled=True)],
    )
    # autouse fixture already stubs _fetch_runtime_sources → [] → env fallback
    resolved = await resolve_analysis_sources(_SOURCES)
    assert [s.url for s in resolved] == ["http://env"]


async def test_activity_uses_runtime_connection_without_env(monkeypatch) -> None:
    # No env source at all — connection comes purely from runtime system_config.
    monkeypatch.setattr(settings, "analysis_sources", [])

    async def _runtime(_sources: object) -> list:
        return [SourceConfig(source_id=STAND_IN, url="http://ui:9000",
                             token="ui-t", enabled=True)]

    monkeypatch.setattr(f"{_MODULE}._fetch_runtime_sources", _runtime)

    async def _store(project_id, source, findings, measures,
                     scan_unit="", known_units=None):
        return 5, 2

    monkeypatch.setattr(f"{_MODULE}.store_external_findings", _store)

    out = await _run("proj-id", STAND_IN, project_key="proj")
    assert out["skipped"] is False
    assert out["findings"] == 1
