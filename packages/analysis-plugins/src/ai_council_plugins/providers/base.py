"""The contract every analysis engine implements (ADR-040).

Native (L1-L10) is one provider; SonarQube is another; Semgrep/CodeQL could be
more. Providers are registered in :class:`ProviderRegistry` and selected at
runtime — ``source`` is data, so there is no per-vendor subclass hierarchy beyond
the concrete provider that knows how to talk to its engine.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ai_council_plugins.providers.types import ProviderResult, SourceInfo, SourceKind


class AnalysisProvider(ABC):
    """A pluggable analysis engine producing normalized findings/measures.

    Concrete providers set the three identity attributes as class attributes and
    implement :meth:`is_enabled` and :meth:`run`.
    """

    #: Stable source identifier (e.g. ``"ai-council"``, ``"sonarqube"``).
    source_id: str
    #: Human-readable engine name.
    name: str
    #: Whether this is AI Council's own engine or a third-party analyzer.
    kind: SourceKind

    @abstractmethod
    def is_enabled(self) -> bool:
        """Whether this source is configured and should be offered/run.

        Native is always enabled; an external source is enabled only once a
        connection has been configured (opt-in).
        """

    def source_info(self) -> SourceInfo:
        """Identity record for this source (maps to an ``:AnalysisSource`` node)."""
        return SourceInfo(source_id=self.source_id, name=self.name, kind=self.kind)

    @abstractmethod
    async def run(self, project_id: str, project_path: Path) -> ProviderResult:
        """Analyze a project and return normalized findings/measures."""
