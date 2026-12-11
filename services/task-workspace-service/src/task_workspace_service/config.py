from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """task-workspace-service configuration (ADR-034).

    Lives in its own Postgres database (``ai_council_task_workspace``,
    docker init step in T-WD-013) and consumes Redis db 2 (rag-service
    occupies db 0, api-gateway occupies db 1) for the hot
    diff + enrichment cache.
    """

    service_name: str = "task-workspace-service"
    grpc_port: int = 50059
    http_port: int = 8009

    # PostgreSQL — own database, NOT the shared ``ai_council`` one.
    # Telemetry-service is the precedent for a separate-DB domain
    # (ADR-010 «database per service»).
    database_url: str = (
        "postgresql+asyncpg://council:password@localhost:5432/ai_council_task_workspace"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 5
    db_pool_timeout: float = 30.0

    # Redis — db 2 (rag=0, gateway=1).  Cache key shape:
    # ``task_workspace:{task_id}:{head_sha}:{wt_hash}`` for the diff,
    # plus ``...:enrichment`` suffix for the enrichment payload.
    redis_url: str = "redis://localhost:6379/2"

    # Cache TTL (seconds).  ADR-034 §Lifecycle picks 1h: long enough
    # to be useful for tab-switching workflows, short enough to bound
    # the staleness window if the NATS push channel is mid-deploy.
    cache_ttl_seconds: int = 3600

    # Downstream Council-side gRPC services that this service depends on.
    state_service_address: str = "localhost:50054"
    graph_service_address: str = "localhost:50052"
    # agent-gateway's INTERNAL (cluster-private) gRPC port — NOT the
    # public reverse-channel listener.  This is the seam every Council
    # consumer of an agent op rides through (rag-service uses the same).
    agent_gateway_address: str = "localhost:50101"

    # Default per-op deadline when the service dispatches a council-agent
    # op via agent-gateway (currently only ``GetDiff``).  Mirrors the
    # rag-service ``dispatch_get_diff`` choice so the two consumers of
    # agent diffs experience the same timeout envelope.
    agent_dispatch_timeout_seconds: int = 30


settings = Settings()
