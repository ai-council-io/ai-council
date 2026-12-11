"""A developer VM's agent tokens after enrolment: a fresh one for the same VM, and what the ledger
says about one (RN-5.2).

A class of its own, mixed into `repository.StateRepository`, which only assembles the areas.
Enrolment itself — the VM row and its first token in one transaction — lives in
`vm_storage.VmStorage.create_developer_vm_with_token`.

Renewal is a new ``vm_agent_token`` row for the SAME ``vm_id``: the tasks bound to a VM hold that
id (``task.vm_id``, ``ON DELETE SET NULL``), so replacing the machine would strand them. The VM's
earlier live tokens are revoked in the same transaction, and the two places an agent
authenticates refuse a revoked token by asking ``vm_agent_token_state``.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import DeveloperVM, VMAgentToken

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VmTokenIssue:
    """A fresh agent token for an existing VM, as the ledger now holds it."""

    vm: DeveloperVM
    token_jti: str
    scopes: tuple[str, ...]
    tokens_retired: int


#: Why a VM got no fresh token: no such VM for this user, the VM is revoked, or it has no token
#: to carry its grants from.
TokenRefusal = Literal["missing", "revoked", "no_grants"]


class VmTokenStorage:
    """Renewal and token state over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def issue_developer_vm_token(
        self, *, vm_id: str, user_id: str, expires_at: datetime,
    ) -> VmTokenIssue | TokenRefusal:
        """A new ledger token for an existing VM; its other live tokens revoked, one transaction.

        The VM row is untouched. The grants come from the VM's newest token: renewal changes the
        credential, never what it may do. The VM row is locked for the transaction, so two
        renewals cannot both leave a live token behind.
        """
        async with self._session_factory() as session:
            vm = await _vm_to_renew(session, vm_id, user_id)
            if not isinstance(vm, DeveloperVM):
                return vm
            scopes = await _newest_grants(session, vm_id)
            if not scopes:
                return "no_grants"
            now = datetime.now(UTC)
            retired = await _revoke_live_tokens(session, vm_id, now)
            token_jti = uuid4().hex
            session.add(VMAgentToken(
                token_jti=token_jti, vm_id=vm_id, user_id=user_id, scopes=list(scopes),
                issued_at=now, expires_at=expires_at, company_id=vm.company_id,
            ))
            await session.commit()
            await session.refresh(vm)
        logger.info(
            "Developer VM token issued: id=%s user=%s jti=%s retired=%d", vm_id, user_id, token_jti, retired,
        )
        return VmTokenIssue(vm=vm, token_jti=token_jti, scopes=tuple(sorted(scopes)), tokens_retired=retired)

    async def vm_agent_token_state(self, vm_id: str, token_jti: str) -> str:
        """``live``, ``revoked`` or ``unknown``: the ledger's word on one agent token of a VM.

        ``unknown`` also for a jti that belongs to ANOTHER VM — one VM's token never vouches for
        another. Expiry is not judged here: the JWT's own ``exp`` already bounds it.
        """
        async with self._session_factory() as session:
            row = (await session.execute(
                select(VMAgentToken.revoked_at).where(
                    VMAgentToken.token_jti == token_jti, VMAgentToken.vm_id == vm_id,
                ),
            )).one_or_none()
        if row is None:
            return "unknown"
        return "live" if row[0] is None else "revoked"


async def _vm_to_renew(session: AsyncSession, vm_id: str, user_id: str) -> DeveloperVM | TokenRefusal:
    """The owner's VM, locked for the renewal — or why there is none to renew."""
    vm = (await session.execute(
        select(DeveloperVM)
        .where(DeveloperVM.id == vm_id, DeveloperVM.user_id == user_id)
        .with_for_update(),
    )).scalar_one_or_none()
    if vm is None:
        return "missing"
    if vm.revoked_at is not None or vm.enrollment_status == "revoked":
        return "revoked"
    return vm


async def _newest_grants(session: AsyncSession, vm_id: str) -> Sequence[str]:
    """The scopes of the VM's most recently issued token; empty when it has none."""
    scopes = (await session.execute(
        select(VMAgentToken.scopes)
        .where(VMAgentToken.vm_id == vm_id)
        .order_by(VMAgentToken.issued_at.desc())
        .limit(1),
    )).scalar_one_or_none()
    return scopes or ()


async def _revoke_live_tokens(session: AsyncSession, vm_id: str, at: datetime) -> int:
    """Mark the VM's live tokens revoked; how many there were."""
    result = await session.execute(
        update(VMAgentToken)
        .where(VMAgentToken.vm_id == vm_id, VMAgentToken.revoked_at.is_(None))
        .values(revoked_at=at),
    )
    # UPDATE returns CursorResult; pyright narrows to base Result.
    return result.rowcount or 0  # type: ignore[attr-defined]
