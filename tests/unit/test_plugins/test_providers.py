"""Tests for the source-first AnalysisProvider abstraction + registry (ADR-040)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from ai_council_plugins.providers import (
    AnalysisProvider,
    Finding,
    FindingCategory,
    Measure,
    NativeProvider,
    ProviderRegistry,
    ProviderResult,
    Severity,
    SourceInfo,
    SourceKind,
)


class _ExternalStandIn(AnalysisProvider):
    """An external engine as a build's extension would add one: enabled only with a connection."""

    source_id = "stand-in"
    name = "Stand-in"
    kind = SourceKind.EXTERNAL

    def __init__(self, *, enabled: bool = False) -> None:
        self._enabled = enabled

    def is_enabled(self) -> bool:
        return self._enabled

    async def run(self, project_id: str, project_path: Path) -> ProviderResult:
        raise NotImplementedError

# --------------------------------------------------------------------------- types


def test_source_info_carries_engine_metadata() -> None:
    info = SourceInfo(
        source_id="sonarqube",
        name="SonarQube",
        kind=SourceKind.EXTERNAL,
        version="2026.1",
        edition="community",
        url="http://sonar:9000",
    )
    assert info.kind is SourceKind.EXTERNAL
    assert info.edition == "community"


def test_finding_uses_normalized_enums_and_keeps_raw() -> None:
    f = Finding(
        source="sonarqube",
        rule_id="java:S1192",
        severity=Severity.HIGH,  # normalized; "MAJOR" is SonarQube's raw scale
        category=FindingCategory.CODE_SMELL,
        message="Define a constant instead of duplicating this literal",
        file_path="src/Foo.java",
        line=42,
        raw_severity="MAJOR",
        raw_type="CODE_SMELL",
    )
    assert f.source == "sonarqube"
    assert isinstance(f.category, FindingCategory)
    assert f.raw_severity == "MAJOR"


def test_finding_is_frozen() -> None:
    f = Finding(
        source="ai-council",
        rule_id="god_class",
        severity=Severity.HIGH,
        category=FindingCategory.CODE_SMELL,
        message="God class",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.message = "changed"  # type: ignore[misc]


def test_measure_is_vendor_neutral() -> None:
    m = Measure(source="sonarqube", metric_key="coverage", value="87.5", unit="%")
    assert m.source == "sonarqube"
    assert m.metric_key == "coverage"


def test_provider_result_bundles_source_findings_measures() -> None:
    info = SourceInfo(source_id="ai-council", name="AI Council", kind=SourceKind.NATIVE)
    result = ProviderResult(source=info)
    assert result.findings == ()
    assert result.measures == ()
    assert result.source.source_id == "ai-council"


# ------------------------------------------------------------------------ registry


def test_registry_register_get_and_all() -> None:
    reg = ProviderRegistry()
    native = NativeProvider()
    reg.register(native)
    assert reg.get("ai-council") is native
    assert native in reg.all()


def test_registry_rejects_duplicate_source_id() -> None:
    reg = ProviderRegistry()
    reg.register(NativeProvider())
    with pytest.raises(ValueError, match="already registered"):
        reg.register(NativeProvider())


def test_registry_get_missing_raises() -> None:
    reg = ProviderRegistry()
    with pytest.raises(KeyError, match="semgrep"):
        reg.get("semgrep")


def test_registry_enabled_filters_disabled_sources() -> None:
    reg = ProviderRegistry()
    reg.register(NativeProvider())
    reg.register(_ExternalStandIn())  # disabled by default
    enabled_ids = {p.source_id for p in reg.enabled()}
    assert enabled_ids == {"ai-council"}


# ------------------------------------------------------------------ native provider


def test_native_provider_identity() -> None:
    native = NativeProvider()
    assert native.source_id == "ai-council"
    assert native.kind is SourceKind.NATIVE
    assert native.is_enabled() is True
    assert native.source_info().source_id == "ai-council"
    assert isinstance(native, AnalysisProvider)


async def test_native_provider_run_is_staged() -> None:
    native = NativeProvider()
    with pytest.raises(NotImplementedError):
        await native.run("proj", Path("/tmp/proj"))
