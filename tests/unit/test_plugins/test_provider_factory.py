"""The provider registry a build assembles: native always, externals as given (ADR-040)."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.providers import (
    AnalysisProvider,
    ProviderResult,
    SourceKind,
    build_registry,
)


class _External(AnalysisProvider):
    source_id = "stand-in"
    name = "Stand-in"
    kind = SourceKind.EXTERNAL

    def is_enabled(self) -> bool:
        return True

    async def run(self, project_id: str, project_path: Path) -> ProviderResult:
        raise NotImplementedError


def test_build_registry_always_includes_native() -> None:
    reg = build_registry()
    assert {p.source_id for p in reg.all()} == {"ai-council"}
    assert {p.source_id for p in reg.enabled()} == {"ai-council"}


def test_build_registry_adds_externals() -> None:
    reg = build_registry([_External()])
    assert {p.source_id for p in reg.all()} == {"ai-council", "stand-in"}
    assert {p.source_id for p in reg.enabled()} == {"ai-council", "stand-in"}
