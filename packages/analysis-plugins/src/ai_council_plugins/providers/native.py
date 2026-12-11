"""AI Council's own L1-L10 pipeline modeled as an analysis source (ADR-040).

Native analysis already runs through analysis-worker's layered runner; exposing
it behind this unified provider entrypoint (so native and external sources share
one selection/execution path) is wired in a later phase. Here it provides the
source identity that registers the ``:AnalysisSource {id:"ai-council"}`` node and
participates in the registry alongside external providers.
"""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.providers.base import AnalysisProvider
from ai_council_plugins.providers.types import ProviderResult, SourceKind


class NativeProvider(AnalysisProvider):
    """The built-in AI Council analyzer. Always enabled."""

    source_id = "ai-council"
    name = "AI Council"
    kind = SourceKind.NATIVE

    def is_enabled(self) -> bool:
        return True

    async def run(self, project_id: str, project_path: Path) -> ProviderResult:
        raise NotImplementedError(
            "NativeProvider.run is wired to the layered pipeline in a later phase "
            "(phase 1.7/phase 1.8); native analysis currently runs via the analysis-worker runner."
        )
