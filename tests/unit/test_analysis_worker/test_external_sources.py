"""Tests for per-project external-source selection (phase 1.9.b, ADR-040 §6.2)."""

from __future__ import annotations

import json

import pytest
from analysis_worker.config import SourceConfig
from analysis_worker.external_source_table import ScanPlan
from analysis_worker.external_sources import (
    ProjectSourceSetting,
    coerce_project_key,
    parse_project_source_settings,
    parse_source_connection,
    select_external_sources,
    system_config_key,
)


def _settings(section: object) -> str:
    return json.dumps({"analysis_sources": section})


def test_parse_returns_empty_for_blank_or_missing_section() -> None:
    assert parse_project_source_settings("") == {}
    assert parse_project_source_settings("{}") == {}
    assert parse_project_source_settings(json.dumps({"other": 1})) == {}


def test_parse_tolerates_malformed_json_and_bad_entries() -> None:
    assert parse_project_source_settings("not json") == {}
    # section is not an object
    assert parse_project_source_settings(_settings("nope")) == {}
    # a non-object per-source entry is skipped, a good sibling survives
    parsed = parse_project_source_settings(_settings({
        "bad": "x",
        "sonarqube": {"enabled": True, "project_key": "k"},
    }))
    assert parsed == {"sonarqube": ProjectSourceSetting(enabled=True, project_key="k")}


def test_parse_defaults_enabled_false_and_blank_key() -> None:
    parsed = parse_project_source_settings(_settings({"sonarqube": {}}))
    assert parsed["sonarqube"] == ProjectSourceSetting(enabled=False, project_key="")


def test_parse_reads_build_command_override() -> None:
    parsed = parse_project_source_settings(_settings(
        {"sonarqube": {"enabled": True, "build_command": "dotnet build -c Release"}}))
    assert parsed["sonarqube"].build_command == "dotnet build -c Release"


def test_parse_reads_scan_exclusions() -> None:
    parsed = parse_project_source_settings(json.dumps({
        "analysis_sources": {
            "sonarqube": {"enabled": True, "scan_exclusions": "tests/reference/**"},
        },
    }))
    assert parsed["sonarqube"].scan_exclusions == "tests/reference/**"


def test_parse_defaults_scan_exclusions_to_empty() -> None:
    parsed = parse_project_source_settings(json.dumps({
        "analysis_sources": {"sonarqube": {"enabled": True}},
    }))
    assert parsed["sonarqube"].scan_exclusions == ""


_GLOBAL = [SourceConfig(
    source_id="sonarqube", url="http://s:9000", token="t", enabled=True)]


def test_select_requires_per_project_opt_in() -> None:
    # globally connectable but NOT enabled per project -> not selected (opt-in)
    assert select_external_sources(
        global_sources=_GLOBAL, per_project={},
        project_name="proj", project_id="pid") == []


def test_select_returns_enabled_source_with_name_as_default_key() -> None:
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(enabled=True)},
        project_name="my-proj", project_id="pid")
    assert len(out) == 1
    assert out[0]["source_id"] == "sonarqube"
    assert out[0]["project_key"] == "my-proj"
    # scan defaults to "false" — _GLOBAL has scan_self=False (pull-first).
    assert out[0]["scan"] == "false"


_PLAN = ScanPlan(route={"queue": "q-elsewhere", "activity": "scan_it"}, language="python")


def test_select_threads_build_command_and_exclusions_without_a_scan() -> None:
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(
            enabled=True, build_command="make all", scan_exclusions="docs/**")},
        project_name="my-proj", project_id="pid")
    assert out[0]["build_command"] == "make all"
    assert out[0]["scan_exclusions"] == "docs/**"
    assert out[0]["scan"] == "false"
    assert "scan_route" not in out[0]


def test_select_carries_the_plan_of_a_source_that_scans() -> None:
    # The route is the source's own; the selection carries it whole, as JSON the
    # orchestrator reads, with the language the plan named.
    asked: list[tuple[str, ProjectSourceSetting]] = []

    def plan(source: SourceConfig, toggle: ProjectSourceSetting) -> ScanPlan | None:
        asked.append((source.source_id, toggle))
        return _PLAN

    toggle = ProjectSourceSetting(enabled=True, build_command="make")
    out = select_external_sources(
        global_sources=_GLOBAL, per_project={"sonarqube": toggle},
        project_name="my-proj", project_id="pid", plan_scan=plan)
    assert out[0]["scan"] == "true"
    assert json.loads(out[0]["scan_route"]) == {"queue": "q-elsewhere", "activity": "scan_it"}
    assert out[0]["language"] == "python"
    assert asked == [("sonarqube", toggle)]


def test_select_keeps_a_source_without_a_plan_pull_only() -> None:
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(enabled=True)},
        project_name="my-proj", project_id="pid", plan_scan=lambda source, toggle: None)
    assert out[0]["scan"] == "false"
    assert out[0]["language"] == ""
    assert "scan_route" not in out[0]


def test_select_uses_project_key_override() -> None:
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(
            enabled=True, project_key="override-key")},
        project_name="my-proj", project_id="pid")
    assert out[0]["project_key"] == "override-key"


def test_select_falls_back_to_project_id_when_no_name() -> None:
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(enabled=True)},
        project_name="", project_id="pid")
    assert out[0]["project_key"] == "pid"


@pytest.mark.parametrize(("raw", "expected"), [
    ("odoo/northwind", "odoo__northwind"),              # forge owner/repo slash -> __
    ("group/sub/repo", "group__sub__repo"),       # reversible: __ <-> /
    ("a_b/c", "a_b__c"),                           # single _ kept, slash -> __
    ("My Proj (v2)!", "My_Proj_v2"),              # other junk collapses to _
    ("a.b-c:d_e", "a.b-c:d_e"),                   # already-valid chars kept
    ("///", "project"),                            # nothing valid → placeholder
    ("123", "p_123"),                              # all-digit gets a non-digit
    ("", "project"),
])
def test_coerce_project_key(raw: str, expected: str) -> None:
    assert coerce_project_key(raw) == expected


def test_select_coerces_forge_style_name_into_valid_key() -> None:
    # The real prod bug: project name "odoo/northwind" -> the '/' is illegal in a
    # SonarQube key (scanner rejects it; the read API 404s). The derived key must
    # be coerced so scan (push) and pull (read) both use the same valid key, with
    # a reversible '/' -> '__' mapping.
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(enabled=True)},
        project_name="odoo/northwind", project_id="pid")
    assert out[0]["project_key"] == "odoo__northwind"


def test_select_trusts_explicit_override_verbatim() -> None:
    # An operator-provided key is the exact analyzer key — never coerced.
    out = select_external_sources(
        global_sources=_GLOBAL,
        per_project={"sonarqube": ProjectSourceSetting(
            enabled=True, project_key="odoo:northwind")},
        project_name="odoo/northwind", project_id="pid")
    assert out[0]["project_key"] == "odoo:northwind"


def test_select_skips_globally_unconnectable_source() -> None:
    # enabled per project, but global config has no token -> not connectable
    no_token = [SourceConfig(source_id="sonarqube", url="http://s:9000", enabled=True)]
    assert select_external_sources(
        global_sources=no_token,
        per_project={"sonarqube": ProjectSourceSetting(enabled=True)},
        project_name="proj", project_id="pid") == []


# --- parse_source_connection (phase 4.1 runtime system_config) -------------------


def test_system_config_key_namespaced_per_source() -> None:
    assert system_config_key("sonarqube") == "analysis_source.sonarqube"


def test_parse_source_connection_builds_enabled_config() -> None:
    cfg = parse_source_connection(
        "sonarqube",
        json.dumps({"url": "http://s:9000", "token": "squ_x", "edition": "community"}),
    )
    assert cfg == SourceConfig(
        source_id="sonarqube", url="http://s:9000", token="squ_x",
        edition="community", enabled=True)


def test_parse_source_connection_edition_optional() -> None:
    cfg = parse_source_connection("sonarqube", json.dumps({"url": "u", "token": "t"}))
    assert cfg is not None
    assert cfg.edition is None
    assert cfg.enabled is True


def test_parse_source_connection_scan_self_defaults_false_and_parses() -> None:
    # Absent -> pull-first (False); present -> the self-hosted/scan flag (§6.7).
    default = parse_source_connection("sonarqube", json.dumps({"url": "u", "token": "t"}))
    assert default is not None
    assert default.scan_self is False
    on = parse_source_connection(
        "sonarqube", json.dumps({"url": "u", "token": "t", "scan_self": True}))
    assert on is not None
    assert on.scan_self is True


def test_parse_source_connection_rejects_incomplete_or_malformed() -> None:
    assert parse_source_connection("sonarqube", "") is None
    assert parse_source_connection("sonarqube", "not json") is None
    assert parse_source_connection("sonarqube", json.dumps({"url": "u"})) is None  # no token
    assert parse_source_connection("sonarqube", json.dumps(["x"])) is None  # not an object
