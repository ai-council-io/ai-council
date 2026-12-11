from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """State service configuration."""

    service_name: str = "state-service"
    grpc_port: int = 50054
    http_port: int = 8004

    # PostgreSQL
    database_url: str = "postgresql+asyncpg://council:password@localhost:5432/ai_council"

    # Connection pool
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_pool_timeout: float = 30.0

    # Fernet keys for ``system_config`` value encryption (T1.11.a).
    # Mirrors ``forge_service.config.token_encryption_keys`` so a single
    # ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` env var (JSON list) covers
    # both encryption surfaces.  Default empty list disables
    # ``Set/GetSystemConfig`` until an operator provisions keys —
    # ``FAILED_PRECONDITION`` is returned for any caller-driven
    # encryption / decryption attempt in that state.  First entry is the
    # primary key (encrypts new values); the rest are legacy keys for
    # decryption during rotation.
    token_encryption_keys: list[str] = []

    # Default tenant bootstrap (ADR-041, phase 1.4). The SAME deterministic UUID as
    # authz-service (both read ``AI_COUNCIL_DEFAULT_COMPANY_ID``). On startup,
    # existing tenant-scoped rows with NULL ``company_id`` are backfilled to it.
    default_company_id: str = "00000000-0000-0000-0000-000000000001"

    # Seed admin (ADR-041, phase 1.4) — env-driven so a production deploy can avoid
    # the insecure hardcoded default. Only used on a fresh DB (no users yet);
    # the password should be overridden via ``AI_COUNCIL_SEED_ADMIN_PASSWORD``.
    seed_admin_email: str = "admin@ai-council.local"

    # A computer with Council's hooks reports itself at every session start of an agent (HK-7.4); one
    # silent longer than this is shown as "not heard from", never as working. 72 h, so a weekend
    # away from the keyboard does not make a computer silent. ``AI_COUNCIL_HOOK_MACHINE_SILENT_AFTER_HOURS``.
    hook_machine_silent_after_hours: int = 72
    seed_admin_password: str = "admin"


settings = Settings()
