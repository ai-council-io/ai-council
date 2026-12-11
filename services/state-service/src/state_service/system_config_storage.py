"""Deployment-wide runtime configuration on the store: Fernet-encrypted values keyed by name, each
write and delete audited (T1.11.a, ADR-024).
"""

from __future__ import annotations

import logging

from sqlalchemy import delete, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    AuditLog,
    SystemConfig,
)

logger = logging.getLogger(__name__)


class SystemConfigStorage:
    """The system_config rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def get_system_config(self, key: str) -> SystemConfig | None:
        """Fetch a single ``system_config`` row by key.

        Returns ``None`` when no row exists (the caller treats this as
        "not configured yet" rather than as an error).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(SystemConfig).where(SystemConfig.key == key),
            )
            return result.scalar_one_or_none()

    async def set_system_config(
        self,
        *,
        key: str,
        value_enc: bytes,
        actor_id: str,
    ) -> SystemConfig:
        """Upsert ``system_config[key] = value_enc`` and write an audit row.

        Single round-trip atomic upsert: ``INSERT ... ON CONFLICT DO
        UPDATE ... RETURNING *, (xmax = 0)``.  The ``xmax`` system column
        in PostgreSQL is ``0`` for a fresh INSERT and the transaction id
        of the prior writer for an UPDATE — the boolean derived from it
        tells us deterministically whether this call hit the insert or
        update path of the upsert without a separate SELECT.  This
        eliminates the SELECT-then-UPSERT race window where two
        concurrent admins could both see "no existing row" and both
        emit audit entries with ``payload_before=None`` even though one
        of them was actually overwriting the other's just-committed row.

        Both the upsert and the audit insert share the same DB session
        and commit so a crash between them is impossible — the audit
        log stays in lock-step with the table.

        ``payload_before`` is metadata-only (key + had_value flag) — the
        plaintext value MUST NOT appear in the audit log; the encrypted
        ciphertext also stays out so a stolen audit row gives an
        attacker no shortcut to compromise.
        """
        from sqlalchemy.dialects.postgresql import insert

        async with self._session_factory() as session:
            stmt = insert(SystemConfig).values(
                key=key,
                value_enc=value_enc,
                updated_by=actor_id or None,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["key"],
                set_={
                    "value_enc": stmt.excluded.value_enc,
                    "updated_by": stmt.excluded.updated_by,
                    "updated_at": func.now(),
                },
            )
            # ``xmax = 0`` is true on the INSERT path and false on the
            # UPDATE path of ON CONFLICT — Postgres-specific idiom.
            result = await session.execute(
                stmt.returning(
                    SystemConfig.key,
                    SystemConfig.value_enc,
                    SystemConfig.updated_at,
                    SystemConfig.updated_by,
                    literal_column("(xmax = 0)").label("was_insert"),
                ),
            )
            row_data = result.mappings().one()
            was_insert = bool(row_data["was_insert"])

            payload_before = None if was_insert else {"key": key, "had_value": True}
            payload_after = {"key": key, "had_value": True}
            session.add(
                AuditLog(
                    entity_type="system_config",
                    entity_id=key,
                    action="set",
                    actor_id=actor_id or None,
                    project_id=None,
                    # Platform configuration belongs to no tenant (ADR-121).
                    company_id=None,
                    payload_before=payload_before,
                    payload_after=payload_after,
                ),
            )

            await session.commit()

        # Construct a detached SystemConfig from the RETURNING row.
        # Mirrors the existing pattern in ``upsert_user_oauth_token`` of
        # returning a model instance after the session has closed —
        # callers (servicer) only read fields, never re-add to a
        # session.
        sc = SystemConfig(
            key=row_data["key"],
            value_enc=row_data["value_enc"],
            updated_at=row_data["updated_at"],
            updated_by=row_data["updated_by"],
        )
        logger.info(
            "system_config set: key=%s actor=%s overwrite=%s",
            key, actor_id, not was_insert,
        )
        return sc

    async def delete_system_config(self, key: str, *, actor_id: str) -> bool:
        """Delete ``system_config[key]`` and audit it. ``False`` if absent.

        Single-statement ``DELETE ... RETURNING key`` — the presence /
        absence of a returned row tells us whether anything was
        actually deleted, so we don't pay for a separate SELECT before
        the DELETE.  No-op deletes (key wasn't present) write no audit
        entry — mirrors the "no row → no event" semantics of revoke /
        cancel paths elsewhere in this repository so the audit log
        isn't polluted with caller probes.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                delete(SystemConfig)
                .where(SystemConfig.key == key)
                .returning(SystemConfig.key),
            )
            deleted_row = result.fetchone()
            if deleted_row is None:
                return False

            session.add(
                AuditLog(
                    entity_type="system_config",
                    entity_id=key,
                    action="delete",
                    actor_id=actor_id or None,
                    project_id=None,
                    # Platform configuration belongs to no tenant (ADR-121).
                    company_id=None,
                    payload_before={"key": key, "had_value": True},
                    payload_after=None,
                ),
            )
            await session.commit()

        logger.info("system_config deleted: key=%s actor=%s", key, actor_id)
        return True

    async def list_system_config_metadata(self) -> list[SystemConfig]:
        """Return rows ordered by key; ``value_enc`` still loaded but the
        servicer projects only metadata onto the wire."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(SystemConfig).order_by(SystemConfig.key.asc()),
            )
            return list(result.scalars().all())
