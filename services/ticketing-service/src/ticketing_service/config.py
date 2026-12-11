from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """ticketing-service configuration (ADR-056).

    Mirrors docsource-service: gRPC + HTTP health transport and a state-service
    endpoint (source of truth for the per-user ticket API keys, the per-project
    source bindings, the per-ticket fingerprint watermark, and the ingestion
    journal). Redmine access is a per-user API KEY (not OAuth), so — unlike
    forge's deployment-global GitLab app — there is no global client id/secret
    and no OAuth flow here.

    Ports align with the compose service map: gRPC 50063, HTTP health 8014
    (forge 50059/8009, docsource 50062/8013).
    """

    service_name: str = "ticketing-service"
    grpc_port: int = 50063
    http_port: int = 8014

    # state-service: per-user ticket credentials (``ticket_credential``),
    # source bindings (``project_ticket_source``), the per-ticket fingerprint
    # watermark (``ticket_record``) and the ingestion journal
    # (``ticket_ingest_run``) — added in phase 2.
    state_service_host: str = "localhost"
    state_service_port: int = 50054

    # Fernet keys for symmetric credential decryption — the SAME
    # ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` set forge / docsource / state use.
    # Kept for parity; whether ticketing-service decrypts the API key itself or
    # receives it decrypted over gRPC (the forge ``GetForgeCredential`` model)
    # is settled in phase 2. Empty = feature disabled until provisioned.
    token_encryption_keys: list[str] = []

    # Per-request timeout (seconds) for outbound calls to ticket systems.
    request_timeout_seconds: float = 30.0


settings = Settings()
