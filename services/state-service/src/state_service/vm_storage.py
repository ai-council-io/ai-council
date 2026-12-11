"""A developer VM's row on the store: enrolment with its first agent token, the listings, revocation,
deletion and the silence sweep (ADR-025).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    AuditLog,
    DeveloperVM,
)
from state_service.vm_company_storage import initially_open_to, listed_for

logger = logging.getLogger(__name__)


class VmNotFoundError(LookupError):
    """``create_task`` was given a VM id that no row carries."""


class VmRevokedError(Exception):
    """``create_task`` was given a revoked VM, which can never take a task.

    Revocation is terminal (T3.2): the agent's tokens are gone and re-enrolling mints a new VM
    id, so a task on this one would sit in ``created`` with nothing to dispatch it. The VM's
    name travels with the error so the refusal can say which machine to replace.
    """

    def __init__(self, vm_name: str) -> None:
        super().__init__(vm_name)
        self.vm_name = vm_name


# Non-terminal task statuses — these are the ones a VM revocation strands (the
# task can no longer be dispatched to the retired vm_id), so they get flipped to
# ``abandoned``. Terminal states (completed/abandoned/archived/deleted) are left.
_ACTIVE_TASK_STATUSES: frozenset[str] = frozenset(
    {"created", "analyzing", "active", "submitted"},
)


#: How often a host reading is appended to ``vm_resource_sample``.
#:
#: The heartbeat arrives every ~10 s and MUST keep doing so — it is the liveness
#: signal Council's silence timer resets on, and slowing it would delay every
#: offline verdict. Sampling is a SEPARATE cadence: one a minute is enough to see
#: the shape of an hour, and it holds the table to ~60 rows per VM rather than
#: 8640 a day.
VM_SAMPLE_MIN_INTERVAL_S = 60


#: How long samples are kept. One hour — the window in which a stand fills a
#: disk, and short enough that the whole table stays trivially small.
VM_SAMPLE_RETENTION_S = 3600


class VmStorage:
    """The developer_vm rows and their first agent token, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def create_developer_vm_with_token(
        self,
        *,
        user_id: str,
        name: str,
        scopes: Sequence[str],
        expires_at: datetime,
        company_id: str | None = None,
        placement: str = "vm",
    ) -> tuple[Any, str, datetime]:
        """Atomically insert developer_vm + vm_agent_token rows, one transaction.

        A VM without its token is impossible. Returns the created DeveloperVM row, the
        token_jti (uuid4 hex) to embed in the JWT, and the expires_at echoed back so the
        caller does not have to mirror its own input through the RPC boundary.
        """
        from state_service.models import DeveloperVM, VMAgentToken

        token_jti = uuid4().hex

        async with self._session_factory() as session:
            vm = DeveloperVM(
                user_id=user_id,
                name=name,
                enrollment_status="pending",
                vm_metadata={"placement": placement},  # where the agent runs (RN-5.2)
                company_id=company_id,
                shared_company_ids=initially_open_to(placement),
            )
            session.add(vm)
            await session.flush()  # populate vm.id so token row can link

            token = VMAgentToken(
                token_jti=token_jti,
                vm_id=vm.id,
                user_id=user_id,
                scopes=list(scopes),
                issued_at=datetime.now(UTC),
                expires_at=expires_at,
                # The token is the VM's, so it carries the VM's company (ADR-121).
                company_id=company_id,
            )
            session.add(token)
            await session.commit()
            await session.refresh(vm)

        logger.info(
            "Developer VM created: id=%s user=%s jti=%s",
            vm.id, user_id, token_jti,
        )
        return vm, token_jti, expires_at

    async def list_developer_vms(
        self, user_id: str = "", company_id: str | None = None,
    ) -> Sequence[Any]:
        """Return enrolled VMs, newest first.

        ADR-041 phase 8.1: ``company_id`` lists every VM in a company, and every VM open to it
        (RN-D21); the gateway then filters to owner / granted / manager-admin / open. Otherwise
        ``user_id`` scopes to a single owner (legacy path).
        """
        from state_service.models import DeveloperVM

        async with self._session_factory() as session:
            stmt = select(DeveloperVM).order_by(DeveloperVM.created_at.desc())
            stmt = stmt.where(listed_for(company_id) if company_id else DeveloperVM.user_id == user_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def list_vm_toolkit_states(
        self, company_id: str | None = None,
    ) -> Sequence[Any]:
        """Every enrolled VM's agent-bundle state, optionally narrowed to one company.

        ``None`` means every company — the fleet-wide toolkit check, which has no tenant.
        That breadth is stated by the CALLER through a ``TenantScope``; this method only
        honours the filter it is handed.

        Revoked rows are returned rather than filtered here: the caller decides which
        statuses it can act on, and a filter in the store would make "no revoked VMs" and
        "the store hides them" the same answer.
        """
        from state_service.models import DeveloperVM

        async with self._session_factory() as session:
            stmt = select(DeveloperVM).order_by(DeveloperVM.created_at.desc())
            if company_id:
                stmt = stmt.where(DeveloperVM.company_id == company_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def revoke_developer_vm(
        self, vm_id: str, user_id: str,
    ) -> tuple[bool, int]:
        """Flip ``revoked_at``/``enrollment_status='revoked'`` + cascade tokens +
        abandon the VM's still-active tasks.

        Returns ``(vm_existed, tokens_revoked_count)``. The VM-existence
        check is scoped by ``user_id`` so callers enumerating arbitrary
        vm_ids never learn whether a row belongs to another user — the
        servicer raises NOT_FOUND for both "missing" and "not-yours".

        Re-enrolling a revoked VM mints a NEW vm_id, so tasks bound to THIS
        (now-revoked) identity can never be dispatched again — the orchestrator
        hits "no agent connected for vm_id=<old>". We flip those tasks to
        ``abandoned`` so the UI shows which tasks are stranded instead of leaving
        them in an active state that silently fails to dispatch.
        """
        from state_service.models import DeveloperVM, Task, VMAgentToken

        now = datetime.now(UTC)
        async with self._session_factory() as session:
            # Existence + ownership check. Single SELECT so we don't spend
            # a round-trip on the common happy-path "already revoked" case.
            existing = await session.execute(
                select(DeveloperVM.id).where(
                    DeveloperVM.id == vm_id,
                    DeveloperVM.user_id == user_id,
                ),
            )
            if existing.scalar_one_or_none() is None:
                return False, 0

            await session.execute(
                update(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .values(enrollment_status="revoked", revoked_at=now),
            )
            # Only flip tokens that are still live — no point rewriting
            # already-revoked rows and the rowcount would lie.
            token_result = await session.execute(
                update(VMAgentToken)
                .where(
                    VMAgentToken.vm_id == vm_id,
                    VMAgentToken.revoked_at.is_(None),
                )
                .values(revoked_at=now),
            )
            # Abandon the VM's still-active tasks (terminal states are left as-is).
            task_result = await session.execute(
                update(Task)
                .where(
                    Task.vm_id == vm_id,
                    Task.status.in_(_ACTIVE_TASK_STATUSES),
                )
                .values(
                    status="abandoned",
                    error_message=(
                        "VM revoked — task stranded on a retired VM identity "
                        "(re-enrolling mints a new vm_id)"
                    ),
                ),
            )
            await session.commit()
            # See existing "rowcount on Result[Any]" pattern lower in this file —
            # type: ignore matches the baseline.
            tokens_revoked = token_result.rowcount  # type: ignore[attr-defined]
            tasks_abandoned = task_result.rowcount  # type: ignore[attr-defined]
        logger.info(
            "Developer VM revoked: id=%s user=%s tokens=%d tasks_abandoned=%d",
            vm_id, user_id, tokens_revoked, tasks_abandoned,
        )
        return True, int(tokens_revoked)

    async def delete_developer_vm(
        self, vm_id: str, user_id: str,
    ) -> tuple[bool, bool, int]:
        """Permanently delete a *revoked* developer_vm row + cascade tokens.

        Returns ``(existed, was_revoked, tokens_deleted)``:

        * ``existed=False`` — no row for this ``(vm_id, user_id)`` pair;
          servicer maps to ``NOT_FOUND`` (ownership-scoped like
          :meth:`revoke_developer_vm`, so enumeration leaks nothing).
        * ``existed=True, was_revoked=False`` — the row exists but is
          still active; servicer maps to ``FAILED_PRECONDITION``. The
          operator must revoke first (which cuts the agent's access);
          deleting a live VM out from under a connected agent is never
          allowed.
        * ``existed=True, was_revoked=True`` — the row was deleted;
          ``tokens_deleted`` is the number of ``vm_agent_token`` ledger
          rows the FK cascade took with it.

        FK fan-out on the DELETE (all referencing FKs carry an explicit
        ``ondelete`` action, so the delete never raises a constraint
        violation):

        * ``vm_agent_token.vm_id`` → CASCADE — the token ledger rows go
          (counted into ``tokens_deleted``; the audit fact below preserves
          the record).
        * ``dev_server.vm_id`` → CASCADE — stale dev-server process rows
          go. They are already dead once the VM is revoked (the agent that
          owned the process is disconnected), so this is pure cleanup.
        * ``task.vm_id`` → SET NULL — historical task rows are KEPT but
          lose their VM pointer. Tasks are durable work records (an MR,
          a diff) that must outlive the VM; nulling the link is the right
          trade vs. either blocking the purge (would make any VM that ran
          a task un-purgeable) or cascade-deleting work history.

        Before the DELETE, an ``audit_log`` row (``action='delete_vm'``)
        is written in the same transaction so the durable trail outlives
        the purged rows — ``audit_log`` carries no FK to ``developer_vm``,
        so it is unaffected by the cascade. This is the systemic
        reconciliation of "operators want a clean list" with the
        migration-010 "never silently lose history" invariant: the
        operational rows go, the audit fact stays.
        """
        from state_service.models import DeveloperVM, VMAgentToken

        async with self._session_factory() as session:
            # Existence + ownership + status read under a row lock so a
            # concurrent revoke/heartbeat can't change the status between
            # our gate check and the DELETE.
            existing = await session.execute(
                select(
                    DeveloperVM.name,
                    DeveloperVM.enrollment_status,
                    DeveloperVM.revoked_at,
                    DeveloperVM.company_id,
                )
                .where(
                    DeveloperVM.id == vm_id,
                    DeveloperVM.user_id == user_id,
                )
                .with_for_update(),
            )
            row = existing.first()
            if row is None:
                return False, False, 0
            name, enrollment_status, revoked_at, vm_company_id = row
            if enrollment_status != "revoked":
                # Active VM — refuse. Caller must revoke first.
                return True, False, 0

            # Count the ledger rows the cascade will remove so the
            # response can report it (the DELETE's own rowcount only
            # covers the developer_vm row).
            token_count_result = await session.execute(
                select(func.count())
                .select_from(VMAgentToken)
                .where(VMAgentToken.vm_id == vm_id),
            )
            tokens_deleted = int(token_count_result.scalar_one())

            # Audit BEFORE the delete, same transaction. payload_before
            # snapshots the row's identity so the trail is self-contained
            # once the row itself is gone.
            session.add(
                AuditLog(
                    entity_type="developer_vm",
                    entity_id=vm_id,
                    action="delete_vm",
                    actor_id=user_id or None,
                    company_id=vm_company_id,
                    payload_before={
                        "name": name,
                        "enrollment_status": enrollment_status,
                        "revoked_at": revoked_at.isoformat() if revoked_at else None,
                        "tokens_deleted": tokens_deleted,
                    },
                    payload_after=None,
                ),
            )
            await session.execute(
                delete(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            await session.commit()
        logger.info(
            "Developer VM deleted: id=%s user=%s tokens=%d",
            vm_id, user_id, tokens_deleted,
        )
        return True, True, tokens_deleted

    async def get_developer_vm(self, vm_id: str) -> DeveloperVM | None:
        """Fetch a single developer_vm row by id, or ``None`` if absent.

        Unlike :meth:`revoke_developer_vm`, this does NOT gate on
        ownership — agent-gateway looks up VMs by ``vm_id`` extracted
        from the agent's JWT (T3.6.b), not by a session user_id.  The
        caller gets the whole row including ``enrollment_status`` so it
        can distinguish "revoked" from "missing".
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            return result.scalar_one_or_none()

    async def expire_stale_developer_vms(self, max_silence_seconds: int) -> int:
        """Flip ``online`` VMs silent longer than the threshold to ``offline``.

        Single batched UPDATE — no per-row round-trip.  ``revoked`` rows
        are preserved (mirrors the heartbeat one-way lock) and ``pending``
        rows are ignored (they haven't heartbeated yet so there is no
        reliable ``last_seen_at``).  Returns the number of rows flipped.
        """
        if max_silence_seconds <= 0:
            raise ValueError("max_silence_seconds must be > 0")

        from state_service.models import DeveloperVM

        cutoff = datetime.now(UTC) - timedelta(seconds=max_silence_seconds)
        async with self._session_factory() as session:
            result = await session.execute(
                update(DeveloperVM)
                .where(
                    DeveloperVM.enrollment_status == "online",
                    DeveloperVM.last_seen_at < cutoff,
                )
                .values(enrollment_status="offline"),
            )
            await session.commit()
            # rowcount on Result[Any] — same pattern as the rest of this file.
            return int(result.rowcount or 0)  # type: ignore[attr-defined]
