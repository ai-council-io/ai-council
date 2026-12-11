from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Telemetry service configuration."""

    service_name: str = "telemetry-service"
    grpc_port: int = 50058
    http_port: int = 8008

    # PostgreSQL (owns the `telemetry` logical database).
    # Dev default mirrors infrastructure/docker-compose.yml's
    # ``${TELEMETRY_USER_PASSWORD:-telemetry_pw}`` fallback so manual
    # ``alembic`` from this directory works without setting env vars.
    database_url: str = (
        "postgresql+asyncpg://telemetry_user:telemetry_pw@localhost:5432/telemetry"
    )

    # Connection pool
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_pool_timeout: float = 30.0

    # How often the background loop re-ensures upcoming monthly partitions.
    # Startup ensure (in _serve_grpc) extends the window on every restart;
    # this loop is defense-in-depth for a service that runs longer than the
    # provisioned window without restarting. Daily is ample for monthly
    # partitions.
    partition_maintenance_interval_seconds: float = 86400.0

    # How many whole months of RAW telemetry to keep before a partition is dropped
    # (AF-95). Migration 001 announced an `ArchiveOldPartitionsWorkflow` that was
    # never written, so nothing has ever removed a partition: on the reference stand
    # `mcp_tool_call` and `client_hook_event` hold 73 729 rows over four months and
    # grow without bound.
    #
    # 15, not 12, and the number is not a preference: the daily aggregates may
    # reconcile a day up to `RECONCILE_HORIZON_DAYS` (400 ≈ 13.2 months) back. A
    # retention window shorter than the horizon would let retention take days the
    # aggregate still had the right to recompute, and those days would freeze holding
    # whatever they last held. The gate `test_retention_outlives_the_reconcile_horizon`
    # keeps the two in step so lowering one is a decision, not an accident.
    retention_months: int = 15


settings = Settings()
