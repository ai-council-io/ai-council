"""Provider registry — plural by design (ADR-040).

Vendor-neutral: the registry knows nothing about any specific engine. Adding a
new analyzer is a registration, not a schema or query change.
"""

from __future__ import annotations

from ai_council_plugins.providers.base import AnalysisProvider


class ProviderRegistry:
    """An ordered set of analysis providers keyed by ``source_id``."""

    def __init__(self) -> None:
        self._providers: dict[str, AnalysisProvider] = {}

    def register(self, provider: AnalysisProvider) -> None:
        """Register a provider; its ``source_id`` must be unique."""
        if provider.source_id in self._providers:
            raise ValueError(f"provider already registered: {provider.source_id}")
        self._providers[provider.source_id] = provider

    def get(self, source_id: str) -> AnalysisProvider:
        """Return the provider for ``source_id`` or raise ``KeyError``."""
        try:
            return self._providers[source_id]
        except KeyError:
            raise KeyError(f"no provider registered for source: {source_id}") from None

    def all(self) -> tuple[AnalysisProvider, ...]:
        """All registered providers (in registration order)."""
        return tuple(self._providers.values())

    def enabled(self) -> tuple[AnalysisProvider, ...]:
        """Only the providers whose source is configured/enabled."""
        return tuple(p for p in self._providers.values() if p.is_enabled())
