"""A task's dev-server process rows on the store: register, status, unregister and reads (T10.4).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime

from ai_council_shared.dev_server_state import (
    CRASHED as DEV_SERVER_CRASHED,
)
from ai_council_shared.dev_server_state import (
    STARTING as DEV_SERVER_STARTING,
)
from ai_council_shared.dev_server_state import (
    STOPPED as DEV_SERVER_STOPPED,
)
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    DevServer,
)
from state_service.stored_text import _fit_to_column

logger = logging.getLogger(__name__)


class DevServerStorage:
    """The dev_server rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def register_dev_server(
        self,
        *,
        task_id: str,
        vm_id: str,
        port: int,
        pid: int,
        started_at: datetime,
        container_host: str = "",
        entrypoints_json: str = "",
    ) -> DevServer | None:
        """Insert (or in-place transition from terminal) a row in ``starting``.

        Atomic ``INSERT ... ON CONFLICT DO UPDATE WHERE`` (T10.4.followup-e
        L1 state-machine layer).  Three outcomes:

        * No existing row → INSERT a fresh ``starting`` row.
        * Existing row in ``crashed``/``stopped`` → UPDATE in place (Start
          retry after a previous failed cycle; vm/port/pid refreshed,
          status flipped to ``starting``, exit_code + error_message
          cleared).
        * Existing row in ``starting``/``running`` → no write; returns
          ``None`` (servicer maps to ``ALREADY_EXISTS``).  The pre-flight
          check in the orchestrator servicer should have caught this; the
          DB-layer rejection is the defence-in-depth backstop against a
          race between the check and this call.

        The single-statement form keeps the decision atomic at the
        ``READ COMMITTED`` isolation Postgres defaults to — no SELECT +
        INSERT race window.
        """
        # Empty string → NULL (host mode carries neither). Model B echoes both
        # from the agent's StartDevServerResponse.
        container_host_val = container_host or None
        entrypoints_val = entrypoints_json or None
        stmt = (
            pg_insert(DevServer)
            .values(
                task_id=task_id, vm_id=vm_id, port=port, pid=pid,
                status=DEV_SERVER_STARTING, started_at=started_at,
                container_host=container_host_val, entrypoints=entrypoints_val,
            )
            .on_conflict_do_update(
                index_elements=[DevServer.task_id],
                set_={
                    "vm_id": vm_id,
                    "port": port,
                    "pid": pid,
                    "status": DEV_SERVER_STARTING,
                    "started_at": started_at,
                    "exit_code": None,
                    "error_message": None,
                    "container_host": container_host_val,
                    "entrypoints": entrypoints_val,
                },
                where=DevServer.status.in_({DEV_SERVER_CRASHED, DEV_SERVER_STOPPED}),
            )
            .returning(DevServer)
        )
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            await session.commit()
            if row is not None:
                await session.refresh(row)
        if row is None:
            logger.info(
                "Dev server register rejected (active row exists): task=%s",
                task_id,
            )
            return None
        logger.info(
            "Dev server registered: task=%s vm=%s port=%d pid=%d",
            task_id, vm_id, port, pid,
        )
        return row

    async def update_dev_server_status(
        self,
        *,
        task_id: str,
        status: str,
        exit_code: int | None,
        error_message: str | None,
        expected_from_statuses: Sequence[str] | None = None,
    ) -> DevServer | None:
        """Conditionally flip ``status`` + populate exit/error fields.

        Returns the refreshed row, or ``None`` when:

        * No row exists for ``task_id`` (servicer maps to ``NOT_FOUND``).
        * ``expected_from_statuses`` was provided and the current row's
          ``status`` is not in that set (state-machine guard fired —
          caller may treat as transient race: another lifecycle op
          changed status between read and write).

        Pass ``expected_from_statuses=None`` for unconditional writes
        (back-compat: reconciliation sweep ``crashed`` writes that
        accept any current status).  Pass a tuple like ``("starting",)``
        when the write is only valid from a specific state.

        Empty-string ``error_message`` is normalised to ``NULL``.
        ``exit_code`` is written verbatim (0 is a valid clean exit).
        """
        async with self._session_factory() as session:
            existing = await session.execute(
                select(DevServer).where(DevServer.task_id == task_id),
            )
            row = existing.scalar_one_or_none()
            if row is None:
                return None
            if (
                expected_from_statuses is not None
                and row.status not in set(expected_from_statuses)
            ):
                logger.info(
                    "Dev server update rejected (status=%s not in %s): task=%s",
                    row.status, list(expected_from_statuses), task_id,
                )
                return None
            # NB: status-vocabulary correctness is enforced by the SQL
            # CHECK constraint (``ck_dev_server_status``) — repo does NOT
            # gate transitions beyond ``expected_from_statuses`` because
            # legitimate no-op writes exist (reconciliation sweep
            # re-writing ``crashed`` → ``crashed`` to refresh
            # ``error_message`` after an agent restart) that a strict
            # ALLOWED_TRANSITIONS table would silently reject.  Callers
            # that want strict transitions pass an explicit
            # ``expected_from_statuses`` tuple — see Start activity's
            # Step-7 ``expected_from_statuses=("starting",)``.
            row.status = status
            row.exit_code = exit_code
            row.error_message = (
                _fit_to_column(DevServer, "error_message", error_message) if error_message else None
            )
            await session.commit()
            await session.refresh(row)
            logger.info(
                "Dev server status updated: task=%s status=%s exit_code=%s",
                task_id, status, exit_code,
            )
            return row

    async def unregister_dev_server(
        self,
        task_id: str,
        *,
        expected_statuses: Sequence[str] | None = None,
    ) -> bool:
        """Hard-delete the row for ``task_id``; conditionally idempotent.

        Returns ``True`` if a row was deleted, ``False`` if none existed
        OR the existing row's status is not in ``expected_statuses``
        (when the filter is supplied — the row stays put).

        Default ``expected_statuses=None`` deletes unconditionally
        (back-compat for cleanup paths like the reconciliation sweep
        and the Stop activity's normal tear-down).  The Start activity's
        cleanup path passes ``("crashed",)`` to avoid racing a parallel
        Stop into a wrong delete.

        Single ``DELETE ... RETURNING task_id`` so missing-row detection
        skips the preliminary SELECT round-trip.
        """
        stmt = delete(DevServer).where(DevServer.task_id == task_id)
        if expected_statuses is not None:
            stmt = stmt.where(DevServer.status.in_(list(expected_statuses)))
        stmt = stmt.returning(DevServer.task_id)
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            deleted_row = result.scalar_one_or_none()
            await session.commit()
            if deleted_row is None:
                return False
            logger.info("Dev server unregistered: task=%s", task_id)
            return True

    async def get_dev_server(self, task_id: str) -> DevServer | None:
        """Fetch a single dev_server row by task_id, or ``None`` if absent."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(DevServer).where(DevServer.task_id == task_id),
            )
            return result.scalar_one_or_none()

    async def list_dev_servers_by_status(
        self, status_filter: Sequence[str],
    ) -> Sequence[DevServer]:
        """Return rows whose ``status`` is in ``status_filter``, oldest first.

        Empty filter rejected at the servicer layer before reaching this
        method.  ASC ordering by ``started_at`` so the reconciliation
        sweep processes oldest rows first (their stale-state window is
        widest).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(DevServer)
                .where(DevServer.status.in_(status_filter))
                .order_by(DevServer.started_at.asc()),
            )
            return list(result.scalars().all())
