"""Base service configuration via pydantic-settings."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseServiceSettings(BaseSettings):
    """Base settings for all AI Council microservices.

    All env vars are read with the AI_COUNCIL_ prefix.
    Example: AI_COUNCIL_LOG_LEVEL=debug
    """

    model_config = SettingsConfigDict(
        env_prefix="AI_COUNCIL_",
        env_nested_delimiter="__",
        case_sensitive=False,
    )

    # Identification
    service_name: str = "unknown"

    # Logging
    log_level: str = "info"
    debug: bool = False

    # NATS
    nats_url: str = "nats://localhost:4222"

    # OpenTelemetry
    otel_endpoint: str = "http://localhost:4317"
    otel_enabled: bool = True
    #: Share of traces kept where a trace STARTS (1.0 keeps all). A service continues its caller's
    #: decision (ParentBased), so lowering this thins whole traces only on the entry points —
    #: api-gateway and mcp-server; on an inner service it affects the traces that begin there.
    #: The default keeps everything because Jaeger's store is itself bounded (docker-compose.yml).
    otel_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)

    # Ports
    http_port: int = 8000
    grpc_port: int = 50051
