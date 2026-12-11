"""Which companies a developer machine is open to (RN-D21): the set, its reader's clause, its writer.

A member of a company in the set runs tasks on the machine without a grant on it. The local agent
starts open to the default company, a developer's own VM to none (``initially_open_to``, read by
the one place a machine is created), and a platform admin changes the set — the gateway decides
who may ask. Mixed into
``repository.StateRepository``, which only assembles the areas.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, any_, literal, or_, select
from sqlalchemy.dialects.postgresql import UUID

from state_service.config import settings
from state_service.developer_vm_wire import COUNCIL_HOST
from state_service.models import AuditLog, DeveloperVM

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

def initially_open_to(placement: str) -> list[str]:
    """The companies a new machine starts open to: the local agent is for the team (RN-D21)."""
    return [settings.default_company_id] if placement == COUNCIL_HOST else []


def listed_for(company_id: str) -> ColumnElement[bool]:
    """A machine a company's listing holds: enrolled in it, or open to it."""
    open_to_it = literal(company_id, UUID(as_uuid=False)) == any_(DeveloperVM.shared_company_ids)
    return or_(DeveloperVM.company_id == company_id, open_to_it)


class VmCompanyStorage:
    """The writer of a machine's company set, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def set_developer_vm_companies(
        self, *, vm_id: str, company_ids: Sequence[str], actor_id: str,
    ) -> DeveloperVM | None:
        """Replace the set and write its audit row, one transaction; ``None`` for no such machine."""
        async with self._session_factory() as session:
            vm = (await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id).with_for_update(),
            )).scalar_one_or_none()
            if vm is None:
                return None
            before = list(vm.shared_company_ids or [])
            vm.shared_company_ids = list(company_ids)
            session.add(AuditLog(
                entity_type="developer_vm", entity_id=vm_id, action="set_vm_companies",
                actor_id=actor_id or None, company_id=vm.company_id,
                payload_before={"shared_company_ids": before},
                payload_after={"shared_company_ids": list(company_ids)},
            ))
            await session.commit()
            await session.refresh(vm)
            return vm
