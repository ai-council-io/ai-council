from __future__ import annotations

from pathlib import Path

from ai_council_plugins.providers import SourceConfig
from ai_council_shared.analysis_contract import ANALYSIS_WORKER_QUEUE
from ai_council_shared.config import BaseServiceSettings

# ``SourceConfig`` now lives in the shared providers package (ADR-040 §6.7) so the
# scan-service shares one connection model with analysis-worker. Re-exported here
# to keep ``from analysis_worker.config import SourceConfig`` callers working.
__all__ = ["Settings", "SourceConfig", "settings"]


class Settings(BaseServiceSettings):
    """Configuration for the analysis-worker service."""

    service_name: str = "analysis-worker"
    grpc_port: int = 50057
    http_port: int = 8007

    # Temporal
    temporal_host: str = "localhost:7233"
    temporal_namespace: str = "ai-council"
    # The name of record is `analysis_contract.ANALYSIS_WORKER_QUEUE`. A worker whose
    # default disagreed with the dispatcher would poll a queue nobody writes to and look
    # merely idle — the failure has no error to read (AF-250).
    task_queue: str = ANALYSIS_WORKER_QUEUE

    # Shared Council working-tree volume (docker-compose ``clones:/clones:ro``).
    # Task-local analysis (T11.5.c.2) reads work-tree snapshot tarballs the
    # orchestrator writes here — the snapshot is too large to cross the Temporal
    # payload boundary, so it travels via this shared volume (claim-check).
    clones_dir: Path = Path("/clones")

    # State service for progress updates
    state_service_host: str = "localhost:50054"

    # Storage services (for per-layer persistence)
    graph_service_host: str = "localhost:50052"
    vector_service_host: str = "localhost:50053"

    # External analysis sources (source-first, ADR-040). JSON list in
    # AI_COUNCIL_ANALYSIS_SOURCES; empty (default) => only the native AI Council
    # engine runs — stack/behavior identical to before.
    analysis_sources: list[SourceConfig] = []

    # How often the external-source health probe asks each connection whether it
    # still works (seconds). Its verdict feeds the System Health alert (ADR-094).
    source_health_interval_s: int = 300


settings = Settings()
