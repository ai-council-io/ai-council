"""Tests for the shared external-source connection model + parser (ADR-040 §6.7).

``SourceConfig`` / ``parse_source_connection`` / ``system_config_key`` moved here
(from analysis-worker) so analysis-worker (pull) and scan-service (scan) share one
implementation. These cover the canonical module; analysis-worker re-export tests
cover the wiring.
"""

from __future__ import annotations

import json

from ai_council_plugins.providers import (
    SourceConfig,
    parse_source_connection,
    system_config_key,
)


def test_system_config_key_is_namespaced_per_source() -> None:
    assert system_config_key("sonarqube") == "analysis_source.sonarqube"
    assert system_config_key("semgrep") == "analysis_source.semgrep"


def test_parse_builds_enabled_config_with_optional_edition() -> None:
    cfg = parse_source_connection(
        "sonarqube",
        json.dumps({"url": "http://s:9000", "token": "t", "edition": "community"}),
    )
    assert cfg == SourceConfig(
        source_id="sonarqube", url="http://s:9000", token="t",
        edition="community", enabled=True)


def test_parse_scan_self_defaults_false_and_reads_flag() -> None:
    off = parse_source_connection("sonarqube", json.dumps({"url": "u", "token": "t"}))
    assert off is not None and off.scan_self is False
    on = parse_source_connection(
        "sonarqube", json.dumps({"url": "u", "token": "t", "scan_self": True}))
    assert on is not None and on.scan_self is True


def test_parse_rejects_incomplete_or_malformed() -> None:
    assert parse_source_connection("sonarqube", "") is None
    assert parse_source_connection("sonarqube", "not json") is None
    assert parse_source_connection("sonarqube", json.dumps({"url": "u"})) is None
    assert parse_source_connection("sonarqube", json.dumps(["x"])) is None


def test_source_config_scan_self_defaults_false() -> None:
    assert SourceConfig(source_id="sonarqube").scan_self is False
