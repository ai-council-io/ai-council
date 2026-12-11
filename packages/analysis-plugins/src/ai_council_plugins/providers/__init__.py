"""Source-first analysis providers (ADR-040).

A provider is a pluggable analysis engine. AI Council's own L1-L10 pipeline is
one source (``ai-council``); external engines plug in as additional providers with
no schema or query change. The open build ships none: a build's extension adds them
(ADR-230), and they answer in the shared types below.
"""

from __future__ import annotations

from ai_council_plugins.providers.base import AnalysisProvider
from ai_council_plugins.providers.connection import (
    SourceConfig,
    parse_source_connection,
    system_config_key,
)
from ai_council_plugins.providers.factory import build_registry
from ai_council_plugins.providers.native import NativeProvider
from ai_council_plugins.providers.registry import ProviderRegistry
from ai_council_plugins.providers.source_status import Remedy, RemedyResult, ServerStatus
from ai_council_plugins.providers.types import (
    AnalysedRevision,
    Finding,
    FindingCategory,
    Measure,
    ProviderResult,
    Severity,
    SourceInfo,
    SourceKind,
)

__all__ = [
    "AnalysedRevision",
    "AnalysisProvider",
    "Finding",
    "FindingCategory",
    "Measure",
    "NativeProvider",
    "ProviderRegistry",
    "ProviderResult",
    "Remedy",
    "RemedyResult",
    "ServerStatus",
    "Severity",
    "SourceConfig",
    "SourceInfo",
    "SourceKind",
    "build_registry",
    "parse_source_connection",
    "system_config_key",
]
