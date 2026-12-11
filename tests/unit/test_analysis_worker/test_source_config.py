"""Tests for the plural analysis_sources config (phase 1.4, ADR-040)."""

from __future__ import annotations

import pytest
from analysis_worker.config import Settings, SourceConfig


def test_source_config_defaults_to_disabled_external() -> None:
    sc = SourceConfig(source_id="sonarqube")
    assert sc.enabled is False
    assert sc.url is None
    assert sc.token is None


def test_no_sources_configured_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_COUNCIL_ANALYSIS_SOURCES", raising=False)
    assert Settings().analysis_sources == []


def test_a_source_is_parsed_from_json_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "AI_COUNCIL_ANALYSIS_SOURCES",
        '[{"source_id":"stand-in","url":"http://engine:9000",'
        '"token":"t_x","edition":"community","enabled":true}]',
    )
    sources = Settings().analysis_sources
    assert [(s.source_id, s.url, s.edition, s.enabled) for s in sources] == [
        ("stand-in", "http://engine:9000", "community", True)]
