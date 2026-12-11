"""Where a developer VM is reached and what it runs: the operator's host address, the toolkit
version an agent reports and an update's start and end (T-VMU).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ai_council_shared import toolkit_status
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    AuditLog,
    DeveloperVM,
)


class VmToolkitStorage:
    """A VM's host address and toolkit columns; each audited write lands in the transaction of its change."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def set_developer_vm_host(
        self, vm_id: str, vm_host: str | None,
        *, if_empty: bool = False, actor_id: str | None = None,
    ) -> DeveloperVM | None:
        """Update the VM's network address column (T10.4.c.0, P10).

        ``vm_host=None`` (or empty string normalised by the servicer)
        clears the column — operator un-configuring a VM that lost
        connectivity.  Returns the refreshed row, or ``None`` when the
        id is unknown (servicer maps to NOT_FOUND).

        ``if_empty=True`` (T10.4.followup-b.2): only write when the
        row's current vm_host is NULL or empty.  Used by agent-
        gateway's heartbeat forwarder so an agent's self-reported IP
        does NOT clobber an operator's explicit override from the
        Settings UI.  Implemented as a **single atomic** UPDATE with
        the empty-check folded into the WHERE clause — eliminates the
        race window that a separate SELECT-then-UPDATE would leave
        between read and write.  Postgres acquires a row-level lock
        on the UPDATE; concurrent operator writes are serialised, and
        their value always wins because the WHERE predicate re-
        evaluates inside the lock window.

        In the ``if_empty=True`` no-write case the caller can't tell
        write-skipped (existing value) from write-applied (was empty)
        from the rowcount alone, so we always re-SELECT and surface
        the current row.  Adds one round-trip per call; acceptable
        for foundation given vm_host writes are rare events.

        ``actor_id`` (T10.4.followup-c): when non-None and the UPDATE
        actually applied (rowcount > 0), an ``audit_log`` row is
        written in the same transaction with ``entity_type=
        'developer_vm'``, ``action='set_vm_host'``, before/after
        payloads carrying the prior and new vm_host literals.  Caller
        contract: api-gateway's operator PUT endpoint sets actor_id
        to the session's user_id; agent-gateway's heartbeat forwarder
        leaves actor_id=None so per-tick self-reports don't flood
        the audit log.  Skip-because-if-empty does NOT emit audit
        (no state change → nothing to audit).  Capture the old value
        via a SELECT inside the same session — operator writes are
        rare enough that the extra round-trip is negligible, and we
        only do it when actor_id is set.
        """
        async with self._session_factory() as session:
            # Capture old vm_host for audit payload_before.  Only
            # needed when actor_id is set (audit path); skipped for
            # the agent-gateway no-audit case to save the round-trip.
            #
            # ``with_for_update()`` acquires a row-level lock that's
            # released on commit, serialising concurrent operator
            # writes on the same VM so the audit row's
            # before/after pair is always adjacent on the timeline.
            # Without it, a concurrent operator UPDATE between our
            # SELECT and our UPDATE could land an intermediate value
            # the audit row would silently elide (before=A, after=C
            # when reality was A→B→C).  Operator writes on the same
            # VM are vanishingly rare so the lock cost is negligible.
            old_vm_host: str | None = None
            vm_company_id: str | None = None
            if actor_id is not None:
                existing = await session.execute(
                    select(DeveloperVM.vm_host, DeveloperVM.company_id)
                    .where(DeveloperVM.id == vm_id)
                    .with_for_update(),
                )
                old_row = existing.first()
                if old_row is None:
                    # Row doesn't exist — caller (servicer) will map
                    # the post-UPDATE None return to NOT_FOUND.  Skip
                    # the rest including the UPDATE; nothing to do.
                    return None
                old_vm_host, vm_company_id = old_row
            if if_empty:
                # Atomic conditional UPDATE: only fires when current
                # value is NULL or empty.  Operator-set non-empty
                # values are protected without a separate SELECT.
                stmt = (
                    update(DeveloperVM)
                    .where(
                        DeveloperVM.id == vm_id,
                        or_(
                            DeveloperVM.vm_host.is_(None),
                            DeveloperVM.vm_host == "",
                        ),
                    )
                    .values(vm_host=vm_host)
                )
            else:
                stmt = (
                    update(DeveloperVM)
                    .where(DeveloperVM.id == vm_id)
                    .values(vm_host=vm_host)
                )
            result = await session.execute(stmt)
            write_applied = (result.rowcount or 0) > 0  # type: ignore[attr-defined]

            # Audit row in the same transaction as the UPDATE — Postgres
            # commits both atomically so a crash between them is
            # impossible.  Emitted only when both (a) an actor was
            # threaded through and (b) the write actually moved state
            # (skipped if_empty paths are no-ops and don't audit).
            if actor_id is not None and write_applied:
                session.add(
                    AuditLog(
                        entity_type="developer_vm",
                        entity_id=vm_id,
                        action="set_vm_host",
                        actor_id=actor_id or None,
                        company_id=vm_company_id,
                        payload_before={"vm_host": old_vm_host or None},
                        payload_after={"vm_host": vm_host or None},
                    ),
                )
            await session.commit()
            # Re-fetch unconditionally so the caller sees the current
            # row regardless of write/skip outcome.  ``None`` here
            # means the row genuinely doesn't exist (servicer maps to
            # NOT_FOUND); skipped-because-non-empty returns the
            # existing row instead.
            refreshed = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            return refreshed.scalar_one_or_none()

    async def record_agent_version(
        self,
        vm_id: str,
        *,
        installed_bundle_id: str,
        agent_version: str,
        last_update_status: str = "",
        last_update_error: str = "",
        last_update_bundle_id: str = "",
    ) -> DeveloperVM | None:
        """Persist the toolkit version the agent reports on AgentHello (T-VMU).

        Always writes ``installed_bundle_id`` + ``agent_version`` — the
        ground truth of what the VM is running right now, reported on
        every accepted handshake by agent-gateway.  When the agent echoes
        a TERMINAL update result (``last_update_status`` ∈ {failed,
        rolled_back}) AND the row is currently mid-update
        (``update_status='updating'``), folds that into
        ``update_status``/``update_error``/``toolkit_updated_at`` so a
        failed/rolled-back update surfaces in the UI even though the agent
        is now happily running the previous bundle (the synchronous
        RpcResponse could only say "scheduled").

        The ``update_status='updating'`` gate makes stale echoes
        idempotent: once the update reaches a terminal state, a later
        routine reconnect carrying the same ``result.json`` echo is
        ignored — only the orchestrator's
        :meth:`record_toolkit_update_result` and an in-flight echo move
        the status.  Success is NOT inferred here (it is confirmed by the
        workflow observing ``installed_bundle_id == requested_bundle_id``)
        to keep a single owner for the success transition.

        Returns the refreshed row, or ``None`` when the id is unknown
        (servicer maps to NOT_FOUND).
        """
        from state_service.models import DeveloperVM

        now = datetime.now(UTC)
        async with self._session_factory() as session:
            existing = await session.execute(
                select(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .with_for_update(),
            )
            vm = existing.scalar_one_or_none()
            if vm is None:
                return None
            values: dict[str, Any] = {
                "installed_bundle_id": installed_bundle_id or None,
                "agent_version": agent_version or None,
            }
            if (
                vm.update_status == toolkit_status.UPDATING
                and last_update_status in toolkit_status.AGENT_TERMINAL_FAILURES
            ):
                values["update_status"] = last_update_status
                values["update_error"] = last_update_error or None
                values["toolkit_updated_at"] = now
                if last_update_bundle_id:
                    values["requested_bundle_id"] = last_update_bundle_id
            elif (
                installed_bundle_id
                and vm.requested_bundle_id
                and installed_bundle_id == vm.requested_bundle_id
                and vm.update_status in toolkit_status.TERMINAL_FAILURES
            ):
                # LATE success: the VM now reports the bundle the last update was
                # trying to reach, yet the row is stuck on a terminal FAILURE (the
                # workflow gave up — e.g. ``timed_out`` — before the slow update
                # finished). Fold it to ``succeeded`` so the UI stops showing a
                # stale failure forever.
                values["update_status"] = toolkit_status.SUCCEEDED
                values["update_error"] = None
                values["toolkit_updated_at"] = now
            await session.execute(
                update(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .values(**values),
            )
            await session.commit()
            refreshed = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            return refreshed.scalar_one()

    async def begin_toolkit_update(
        self,
        vm_id: str,
        target_bundle_id: str,
        *,
        actor_id: str | None = None,
    ) -> DeveloperVM | None:
        """Mark a toolkit update as in flight (T-VMU).

        Flips ``update_status`` to ``updating``, stamps
        ``requested_bundle_id``, and clears any stale ``update_error``.
        When ``actor_id`` is non-None an ``audit_log`` row
        (``action='toolkit_update_requested'``) is written in the same
        transaction (mirrors :meth:`set_developer_vm_host`).  Returns the
        refreshed row, or ``None`` when the id is unknown.
        """
        from state_service.models import DeveloperVM

        async with self._session_factory() as session:
            existing = await session.execute(
                select(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .with_for_update(),
            )
            vm = existing.scalar_one_or_none()
            if vm is None:
                return None
            old_status = vm.update_status
            await session.execute(
                update(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .values(
                    update_status=toolkit_status.UPDATING,
                    requested_bundle_id=target_bundle_id or None,
                    update_error=None,
                ),
            )
            if actor_id is not None:
                session.add(
                    AuditLog(
                        entity_type="developer_vm",
                        entity_id=vm_id,
                        action="toolkit_update_requested",
                        actor_id=actor_id or None,
                        company_id=vm.company_id,
                        payload_before={
                            "update_status": old_status,
                            "installed_bundle_id": vm.installed_bundle_id,
                        },
                        payload_after={
                            "update_status": "updating",
                            "requested_bundle_id": target_bundle_id or None,
                        },
                    ),
                )
            await session.commit()
            refreshed = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            return refreshed.scalar_one()

    async def record_toolkit_update_result(
        self,
        vm_id: str,
        status: str,
        *,
        bundle_id: str = "",
        error: str = "",
        actor_id: str | None = None,
    ) -> DeveloperVM | None:
        """Record the terminal outcome of a toolkit update (T-VMU).

        Writes ``update_status`` + ``update_error`` + ``toolkit_updated_at``
        and, on ``status='succeeded'``, ``installed_bundle_id=bundle_id``
        so the row reflects reality immediately (before the next
        heartbeat).  Authoritative terminal write owned by
        ``UpdateToolkitWorkflow``.  When ``actor_id`` is non-None an
        ``audit_log`` row (``action='toolkit_update_<status>'``) is
        written in the same transaction.  Returns the refreshed row, or
        ``None`` when the id is unknown.
        """
        from state_service.models import DeveloperVM

        now = datetime.now(UTC)
        async with self._session_factory() as session:
            existing = await session.execute(
                select(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .with_for_update(),
            )
            vm = existing.scalar_one_or_none()
            if vm is None:
                return None
            old_status = vm.update_status
            values: dict[str, Any] = {
                "update_status": status or None,
                "update_error": error or None,
                "toolkit_updated_at": now,
            }
            if status == "succeeded" and bundle_id:
                values["installed_bundle_id"] = bundle_id
            await session.execute(
                update(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .values(**values),
            )
            if actor_id is not None:
                session.add(
                    AuditLog(
                        entity_type="developer_vm",
                        entity_id=vm_id,
                        action=(
                            f"toolkit_update_{status}"
                            if status
                            else "toolkit_update_result"
                        ),
                        actor_id=actor_id or None,
                        company_id=vm.company_id,
                        payload_before={"update_status": old_status},
                        payload_after={
                            "update_status": status or None,
                            "bundle_id": bundle_id or None,
                            "error": error or None,
                        },
                    ),
                )
            await session.commit()
            refreshed = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            return refreshed.scalar_one()
