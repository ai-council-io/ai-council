"""Build a provider registry: the always-present native source plus the given externals (ADR-040).

Which external engines a build runs is not decided here: analysis-worker's table of external
sources is where a build's extension plugs one in (ADR-230), and each source constructs its own
provider.
"""

from __future__ import annotations

from collections.abc import Iterable

from ai_council_plugins.providers.base import AnalysisProvider
from ai_council_plugins.providers.native import NativeProvider
from ai_council_plugins.providers.registry import ProviderRegistry


def build_registry(externals: Iterable[AnalysisProvider] = ()) -> ProviderRegistry:
    """Registry with the always-present native source plus the given externals."""
    registry = ProviderRegistry()
    registry.register(NativeProvider())
    for provider in externals:
        registry.register(provider)
    return registry
