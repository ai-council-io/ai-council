from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Authz service configuration (RBAC + multi-tenancy, ADR-041)."""

    service_name: str = "authz-service"
    grpc_port: int = 50061
    http_port: int = 8012

    # PostgreSQL — dedicated database per service (ADR-010). The ``authz_user``
    # role and ``ai_council_authz`` database are provisioned by
    # ``infrastructure/postgres/bootstrap.sh`` (phase 0.4). Overridden in compose via
    # ``AI_COUNCIL_DATABASE_URL``.
    database_url: str = "postgresql+asyncpg://authz_user:password@localhost:5432/ai_council_authz"

    # Connection pool
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_pool_timeout: float = 30.0

    # Default tenant bootstrap (ADR-041, phase 1.4). The SAME deterministic UUID is
    # used by state-service to backfill existing rows — both services read
    # ``AI_COUNCIL_DEFAULT_COMPANY_ID`` so they agree without any cross-service
    # coordination at seed time (``company_id`` is a value, not an FK).
    default_company_id: str = "00000000-0000-0000-0000-000000000001"
    default_company_name: str = "Default Company"

    # ADR-041 phase 10.1: fraction of denied permission checks recorded to authz_audit
    # (1.0 = all). check_permission is low-frequency by design — the gateway
    # resolves most checks locally via GetEffectivePermissions — so the default
    # logs every denial; lower it if a hot direct-check path emerges.
    audit_denial_sample_rate: float = 1.0


settings = Settings()
