"""Pluggy hook specifications for analysis layers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pluggy

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext, AnalysisResult

hookspec = pluggy.HookspecMarker("ai_council")
hookimpl = pluggy.HookimplMarker("ai_council")


class AnalysisHookSpec:
    """Hook specifications for analysis layers.

    Each layer (L1-L10) defines a hook that plugins can implement
    for specific languages.
    """

    # All hookspecs are pluggy schema declarations — no body. Pluggy
    # itself dispatches to plugin implementations; the return-type
    # annotations describe the *plugin* contract, not this stub. The
    # ``...`` body satisfies pyright's "must return value" check
    # without lying about runtime behaviour.

    @hookspec
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult:
        """L1: Extract file/directory structure and language-specific packages."""
        ...

    @hookspec
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult:
        """L2: Extract imports and dependencies between modules."""
        ...

    @hookspec
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult:
        """L3: Compute code metrics (complexity, coupling, cohesion)."""
        ...

    @hookspec
    def analyze_data_layer(self, context: AnalysisContext) -> AnalysisResult:
        """Data Layer: Parse ORM models, DDL, and migrations (FR-21)."""
        ...

    @hookspec
    def detect_architecture_patterns(self, context: AnalysisContext) -> AnalysisResult:
        """L4: Detect architectural patterns (layered, hexagonal, etc.)."""
        ...

    @hookspec
    def detect_design_patterns(self, context: AnalysisContext) -> AnalysisResult:
        """L5: Detect GoF design patterns."""
        ...

    @hookspec
    def check_conventions(self, context: AnalysisContext) -> AnalysisResult:
        """L6: Check naming conventions, docstrings, type hints."""
        ...

    @hookspec
    def analyze_ddd(self, context: AnalysisContext) -> AnalysisResult:
        """L7: DDD analysis — bounded contexts, aggregates, domain events."""
        ...

    @hookspec
    def detect_smells(self, context: AnalysisContext) -> AnalysisResult:
        """L8: Detect architecture and code smells."""
        ...

    @hookspec
    def assess_quality(self, context: AnalysisContext) -> AnalysisResult:
        """L9: ISO 25010 quality assessment, fitness functions."""
        ...

    @hookspec
    def generate_diagrams(self, context: AnalysisContext) -> AnalysisResult:
        """L10: Generate architecture diagrams (Mermaid)."""
        ...

    @hookspec
    def analyze_git_coupling(self, context: AnalysisContext) -> AnalysisResult:
        """Git coupling: COUPLED_WITH edges from co-change history (git log)."""
        ...


def get_plugin_manager() -> pluggy.PluginManager:
    """Create and configure the plugin manager."""
    pm = pluggy.PluginManager("ai_council")
    pm.add_hookspecs(AnalysisHookSpec)
    return pm
