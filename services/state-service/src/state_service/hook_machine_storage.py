"""The ``hook_machines`` rows: what each computer last told Council about its hooks install.

A report writes only its sender's row — the key is (owner of the key, the computer's random id) —
and replaces every fact but ``first_seen_at``. Listing one person's rows is for their profile;
listing every row is for the platform administrator's System Health, and says whose each row is.
Mixed into ``repository.StateRepository`` rather than written in it: that class stands past the
size limits (``tests/size_ratchet_baseline.json``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import HookMachine, User


@dataclass(frozen=True)
class MachineReport:
    """The facts one report carries, as the computer gave them."""

    machine_id: str
    platform: str
    os_name: str
    program: str
    self_update: str
    problems: tuple[str, ...]
    agents: tuple[dict[str, Any], ...]
    council_version: str
    built_at: str
    working_copy: str
    program_stale: bool

    def columns(self) -> dict[str, Any]:
        return {
            "platform": self.platform, "os_name": self.os_name, "program": self.program,
            "self_update": self.self_update, "problems": list(self.problems),
            "agents": [dict(agent) for agent in self.agents], "council_version": self.council_version,
            "built_at": self.built_at, "working_copy": self.working_copy,
            "program_stale": self.program_stale,
        }


class HookMachineStorage:
    """The ``hook_machines`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def record_hook_machine(
        self, *, user_id: str, company_id: str | None, report: MachineReport,
    ) -> tuple[HookMachine, bool]:
        """Write ``user_id``'s row for ``report.machine_id``; ``True`` when it is the first report."""
        facts = {**report.columns(), "company_id": company_id, "reported_at": func.now()}
        statement = (
            insert(HookMachine)
            .values(user_id=user_id, machine_id=report.machine_id, **facts)
            .on_conflict_do_update(index_elements=[HookMachine.user_id, HookMachine.machine_id], set_=facts)
            # xmax is 0 only on the row this statement inserted: the one honest "was it new?".
            .returning(HookMachine, literal_column("(xmax = 0)").label("created"))
        )
        async with self._session_factory() as session:
            row, created = (await session.execute(statement)).one()
            await session.commit()
            return row, bool(created)

    async def list_hook_machines(
        self, *, user_id: str | None, company_id: str | None = None,
    ) -> list[tuple[HookMachine, User]]:
        """``user_id``'s rows, else ``company_id``'s, else every row; each with its owner, newest first."""
        query = select(HookMachine, User).join(User, User.id == HookMachine.user_id)
        if user_id is not None:
            query = query.where(HookMachine.user_id == user_id)
        elif company_id is not None:
            query = query.where(HookMachine.company_id == company_id)
        async with self._session_factory() as session:
            rows = (await session.execute(query.order_by(HookMachine.reported_at.desc()))).all()
            return [(machine, owner) for machine, owner in rows]

    async def delete_hook_machine(self, *, user_id: str, machine_id: str) -> bool:
        """Remove ``user_id``'s row of ``machine_id``; ``False`` when they have none."""
        async with self._session_factory() as session:
            removed = (await session.execute(
                delete(HookMachine)
                .where(HookMachine.user_id == user_id, HookMachine.machine_id == machine_id)
                .returning(HookMachine.machine_id),
            )).scalar_one_or_none()
            await session.commit()
            return removed is not None
