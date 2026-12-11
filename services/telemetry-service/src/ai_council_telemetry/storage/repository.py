"""Async repository wrapping the ``telemetry`` PostgreSQL database.

All write paths use the ``AsyncSession`` returned by the shared
session factory; the repository is the only layer that talks to the
database and the gRPC handlers must go through it. This keeps
resilience (circuit-breaker / retry) and metric instrumentation
centralised.

The repository is intentionally thin — no business logic lives here.
Validation (PII whitelists, session ownership, etc.) runs in the gRPC
handler layer and the repository assumes inputs are already sanitised.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.storage.analytics_storage import AnalyticsStorage
from ai_council_telemetry.storage.hook_clocks import HookClocks
from ai_council_telemetry.storage.ingest_storage import IngestStorage
from ai_council_telemetry.storage.knowledge_access_read_storage import KnowledgeAccessReadStorage
from ai_council_telemetry.storage.knowledge_access_rollup_storage import KnowledgeAccessRollupStorage
from ai_council_telemetry.storage.maintenance_storage import MaintenanceStorage
from ai_council_telemetry.storage.outcome_storage import OutcomeStorage
from ai_council_telemetry.storage.search_quality_storage import SearchQualityStorage
from ai_council_telemetry.storage.session_read_storage import SessionReadStorage
from ai_council_telemetry.storage.session_storage import SessionStorage


class TelemetryRepository(
    SessionReadStorage,
    AnalyticsStorage,
    SearchQualityStorage,
    KnowledgeAccessReadStorage,
    KnowledgeAccessRollupStorage,
    OutcomeStorage,
    SessionStorage,
    IngestStorage,
    MaintenanceStorage,
):
    """Async repository for the ``telemetry`` database, assembled from one ``*_storage`` mixin per area."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        #: Which clock stamped the hook events, and who sent the ones with none (AF-194).
        self.hook_clocks = HookClocks(session_factory)
