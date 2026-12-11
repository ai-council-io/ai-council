from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import uvicorn
from ai_council_shared.datastore_probe import start_datastore_probe
from ai_council_shared.db import create_service_engine
from ai_council_shared.extensions import load_extension
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
)

from state_service.api_key_rpcs import _generate_api_key
from state_service.config import settings
from state_service.crypto import SystemConfigCipher
from state_service.errors import postgres_to_grpc
from state_service.extension import StateExtension
from state_service.health import ping_database, set_engine
from state_service.health import router as health_router
from state_service.password import hash_password, in_a_hashing_thread
from state_service.password_rewrap import wrap_older_password_hashes
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_repository: StateRepository | None = None
# A strong reference to the probe task (asyncio keeps only a weak one).
_datastore_probe_task: asyncio.Task[None] | None = None
# The same for the upgrade pass over password hashes, which the start does not wait for.
_password_wrap_task: asyncio.Task[None] | None = None


def _create_engine() -> AsyncEngine:
    """Create an async SQLAlchemy engine."""
    # Through the shared helper, never SQLAlchemy's constructor: the helper is what
    # sets `pool_pre_ping`, without which the first request after any Postgres restart
    # is served a connection whose server is gone and answers 500.
    return create_service_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Lifecycle management: connect/disconnect PostgreSQL."""
    global _engine, _repository, _datastore_probe_task
    _engine = _create_engine()
    set_engine(_engine)
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    _repository = StateRepository(session_factory)
    # Readiness's own query every 30 s, so a PostgreSQL that stops answering shows on /metrics
    # while state-service stays up (`DatastoreUnreachable`).
    _datastore_probe_task = start_datastore_probe("postgres", partial(ping_database, _engine))
    yield
    _datastore_probe_task.cancel()
    await _engine.dispose()


def create_app() -> FastAPI:
    """Create a FastAPI application for health endpoints."""
    app = FastAPI(
        title="State Service",
        description="State management service (PostgreSQL)",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def _seed_admin_user(repo: StateRepository) -> None:
    """Create default admin user if no users exist, with a default API key."""
    if await repo.has_any_users():
        return
    pw_hash = await in_a_hashing_thread(hash_password, settings.seed_admin_password)
    user = await repo.create_user(
        email=settings.seed_admin_email,
        name="Admin",
        password_hash=pw_hash,
        role="admin",
    )
    logger.warning(
        "Default admin user created (%s). "
        "Change the password immediately! User ID: %s",
        settings.seed_admin_email,
        user.id,
    )
    # Create default API key for admin
    raw_key, key_hash, key_prefix = _generate_api_key()
    await repo.create_api_key(
        user_id=user.id,
        name="default",
        key_hash=key_hash,
        key_prefix=key_prefix,
    )
    logger.warning(
        "Default admin API key created. Save it now — it cannot be retrieved later!\n"
        "  API Key: %s",
        raw_key,
    )


async def _backfill_company_id(repo: StateRepository) -> None:
    """Stamp legacy ROOT rows (projects, VMs, forge rows) with the default company (ADR-041, phase 1.4).

    What this does NOT do: touch a row owned by a project or a VM. Those take their owner's
    company when they are written; stamping them here filed every one of another company's
    rows under the default company on each start (ADR-121).

    Idempotent — only touches rows whose ``company_id`` is still NULL, so it is a
    no-op once the single-tenant data has been migrated to the default company.
    """
    count = await repo.backfill_company_id(settings.default_company_id)
    if count:
        logger.info(
            "Backfilled company_id on %d existing rows -> %s",
            count,
            settings.default_company_id,
        )


async def _repair_impediment_markup(repo: StateRepository) -> None:
    """Take the markup of the call that wrote an impediment report out of its fields (ADR-144).

    The write path refuses a glued call since ADR-135; this repairs the reports stored before it,
    on installs nobody can log in to. Every report it can read is decided: where a value written
    inside a field cannot take its column, the column wins and the value goes to the audit row
    with the report as it was. Nothing is left for a person. Idempotent: a repaired report carries
    no markup to find again.
    """
    outcome = await repo.repair_impediment_markup()
    if outcome.repaired:
        logger.info(
            "Removed the tool-call markup from %d impediment report(s)", len(outcome.repaired),
        )
    for repair in outcome.repaired:
        if repair.discarded:
            logger.info(
                "Impediment report %s kept its own %s over the value written inside a field; the "
                "value is in the audit row", repair.report_id,
                ", ".join(dict.fromkeys(name for name, _ in repair.discarded)),
            )


async def _wrap_older_password_hashes(repo: StateRepository) -> None:
    try:
        done = await wrap_older_password_hashes(repo)
    except Exception:
        logger.exception("Wrapping the password hashes of the older scheme failed; the next start goes on")
        return
    logger.info(
        "Password hashes of the older scheme wrapped in scrypt: %d; left as they were, the row having "
        "changed since it was read: %d", done.wrapped, done.not_as_read,
    )


async def _prepare_stored_data(repo: StateRepository) -> None:
    """What the start does to stored data before serving: each step on its own, a failure logged.

    The wrapping of older password hashes is started here and not waited for (ADR-231, OC-6.10).
    """
    global _password_wrap_task
    try:
        await _seed_admin_user(repo)
    except Exception:
        logger.exception("Failed to seed admin user")
    try:
        await _backfill_company_id(repo)
    except Exception:
        logger.exception("Failed to backfill company_id")
    try:
        await _repair_impediment_markup(repo)
    except Exception:
        logger.exception("Failed to repair the tool-call markup in impediment reports")
    _password_wrap_task = asyncio.create_task(_wrap_older_password_hashes(repo))


async def _migrate_global_gitlab_creds(
    repo: StateRepository, cipher: SystemConfigCipher | None,
) -> None:
    """One-time move of deployment-global GitLab OAuth-app creds to the owning
    user's per-user ``forge_credential`` row (idempotent).

    Before per-user credentials, ``forge.gitlab.client_id`` / ``client_secret``
    lived as single global ``system_config`` rows editable only by the platform
    super-admin. This moves them onto that admin's own
    ``forge_credential(user_id, 'gitlab')`` row so their existing connection
    keeps refreshing, then removes the global rows. The instance ``base_url``
    follows in :func:`_migrate_global_gitlab_base_url`, which must run after
    this one so the row exists to attach it to. No-op once migrated or when the
    encryption cipher / rows are absent.
    """
    if cipher is None:
        return
    id_row = await repo.get_system_config("forge.gitlab.client_id")
    secret_row = await repo.get_system_config("forge.gitlab.client_secret")
    if id_row is None or secret_row is None:
        return  # already migrated, or GitLab was never configured
    owner_id = id_row.updated_by or secret_row.updated_by
    if not owner_id:
        logger.warning(
            "Global GitLab OAuth-app creds present but updated_by is NULL — "
            "cannot attribute to a user; leaving them in place (an admin can "
            "re-enter their app via /settings/forges).",
        )
        return
    existing = await repo.get_forge_credential(owner_id, "gitlab")
    if existing is None:
        # The upsert writes forge_credential.user_id = owner_id, which FKs to
        # users.id. If that user was deleted since they configured the global
        # creds, the upsert raises IntegrityError on every boot (caught
        # upstream and re-logged, but the global rows are never cleared → an
        # infinite re-attempt/re-log loop). Guard: only migrate onto a user
        # that still exists. If the owner is gone, leave the global rows in
        # place — there is no user to attribute them to and nothing safe to
        # delete. (When ``existing`` is non-None the row's FK already proves
        # the user exists, so the already-migrated cleanup path stays as-is.)
        owner = await repo.get_user(owner_id)
        if owner is None:
            logger.warning(
                "Global GitLab OAuth-app creds reference user %s which no "
                "longer exists — cannot migrate to a per-user row; leaving the "
                "global rows in place (an admin can re-enter their app via "
                "/settings/forges).",
                owner_id,
            )
            return
        try:
            client_id = cipher.decrypt(id_row.value_enc)
        except ValueError:
            logger.exception(
                "Cannot decrypt global forge.gitlab.client_id — skipping "
                "per-user migration",
            )
            return
        # The secret ciphertext uses the same cipher/key set as forge_credential
        # (both driven by AI_COUNCIL_TOKEN_ENCRYPTION_KEYS), so it can be copied
        # verbatim without a decrypt/re-encrypt round-trip.
        await repo.upsert_forge_credential(
            user_id=owner_id,
            provider="gitlab",
            client_id=client_id,
            client_secret_enc=secret_row.value_enc,
        )
        logger.info(
            "Migrated global GitLab OAuth-app creds to per-user row for %s",
            owner_id,
        )
    await repo.delete_system_config("forge.gitlab.client_id", actor_id=owner_id)
    await repo.delete_system_config("forge.gitlab.client_secret", actor_id=owner_id)
    logger.info("Removed deployment-global forge.gitlab.client_id/secret rows")


async def _migrate_global_gitlab_base_url(
    repo: StateRepository,
    cipher: SystemConfigCipher | None,
) -> None:
    """Move the deployment-wide GitLab ``base_url`` onto every user's row.

    The data half of migration 044. A GitLab OAuth application is issued by one
    instance and its ``client_id`` is meaningless on another, so the instance
    belongs beside the pair rather than in a global row that an admin could
    change out from under everyone.

    Copies the decrypted global value onto every ``provider='gitlab'``
    credential that has no ``base_url`` yet, then removes the global row. Rows
    that already carry one are left alone, which makes this idempotent and
    keeps a user who has since re-registered against a different instance from
    being dragged back to the old one.

    No-op when the cipher or the global row is absent (already migrated, or
    GitLab was never configured). Runs before the schema-only Alembic step is
    forgotten about: the column exists by then, so a partial run just leaves
    rows for the next boot.
    """
    if cipher is None:
        return
    row = await repo.get_system_config("forge.gitlab.base_url")
    if row is None:
        return  # already migrated, or GitLab was never configured
    try:
        base_url = cipher.decrypt(row.value_enc)
    except ValueError:
        logger.exception(
            "Cannot decrypt global forge.gitlab.base_url — leaving it in place; "
            "users must re-enter the instance with their app in Settings > "
            "Git Forges",
        )
        return

    filled = await repo.backfill_forge_credential_base_url("gitlab", base_url)
    await repo.delete_system_config(
        "forge.gitlab.base_url", actor_id=row.updated_by or "",
    )
    logger.info(
        "Moved deployment-global forge.gitlab.base_url onto %d per-user "
        "credential row(s) and removed the global row",
        filled,
    )


def build_servicer(
    repository: StateRepository, cipher: SystemConfigCipher | None, extension: StateExtension | None = None,
) -> StateServiceImpl:
    """The servicer with this build's extension (ADR-230); the contract's own when none is installed."""
    return StateServiceImpl(
        repository,
        system_config_cipher=cipher,
        extension=extension if extension is not None else load_extension("state_service", StateExtension),
    )


def grpc_services(repository: StateRepository, cipher: SystemConfigCipher | None) -> list[object]:
    """The open servicer and the build's own, served on one port under the same wrappers (ADR-230).

    The extension is loaded once, so the servicer's checks and the build's services are one object.
    """
    extension = load_extension("state_service", StateExtension)
    return [build_servicer(repository, cipher, extension), *extension.grpc_handlers(repository, cipher)]


async def _serve_grpc() -> None:
    """Start gRPC server with PostgreSQL initialization."""
    global _engine, _repository
    if _engine is None:
        _engine = _create_engine()
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    _repository = StateRepository(session_factory)

    await _prepare_stored_data(_repository)

    cipher: SystemConfigCipher | None = None
    if settings.token_encryption_keys:
        cipher = SystemConfigCipher(list(settings.token_encryption_keys))
    else:
        logger.warning(
            "AI_COUNCIL_TOKEN_ENCRYPTION_KEYS is empty — system_config "
            "Get/Set RPCs will reject calls with FAILED_PRECONDITION until "
            "an operator provisions keys",
        )

    try:
        await _migrate_global_gitlab_creds(_repository, cipher)
        # Order matters: the pair must exist on the row before the instance is
        # attached to it, so the freshly-migrated admin row gets a base_url too.
        await _migrate_global_gitlab_base_url(_repository, cipher)
    except Exception:
        logger.exception("Failed to migrate global GitLab creds to per-user")

    # A malformed value the caller sent is the CALLER's to fix, and until this mapper existed
    # it reached them as `UNKNOWN: Internal Server Error` with a traceback in our log —
    # `UNKNOWN` is in the shared retry set, so a request that can never succeed was replayed
    # (2 344 times in one production window for one id shape).
    await serve_grpc(
        grpc_services(_repository, cipher), port=settings.grpc_port, exception_mapper=postgres_to_grpc,
    )


async def serve_http() -> None:
    """Start HTTP server for health endpoints."""
    app = create_app()
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=settings.http_port,
        log_level="info",
    )
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    """Start both servers in parallel."""
    setup_tracing(settings)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )
    await asyncio.gather(
        _serve_grpc(),
        serve_http(),
    )


def _run_migrations() -> None:
    """Run Alembic database migrations before starting servers."""
    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config()
    migrations_path = str(Path(__file__).parent / "migrations")
    alembic_cfg.set_main_option("script_location", migrations_path)
    alembic_cfg.set_main_option("sqlalchemy.url", settings.database_url)

    logger.info("Running database migrations...")
    command.upgrade(alembic_cfg, "head")
    logger.info("Database migrations completed")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    _run_migrations()
    asyncio.run(main())
