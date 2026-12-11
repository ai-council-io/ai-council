"""A developer VM's heartbeat on the store: last seen, the latest host reading and the hour of
samples behind it (migration 046).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, literal, select, update
from sqlalchemy import insert as sa_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    DeveloperVM,
    VMResourceSample,
)
from state_service.vm_storage import VM_SAMPLE_MIN_INTERVAL_S, VM_SAMPLE_RETENTION_S


class VmHeartbeatStorage:
    """The heartbeat write and the vm_resource_sample series, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def update_developer_vm_last_seen(
        self, vm_id: str, resources: dict[str, float] | None = None,
    ) -> DeveloperVM | None:
        """Record a heartbeat: ``last_seen_at=now()``.

        Flips ``enrollment_status`` to ``online`` only when the row is
        currently ``pending`` or ``offline`` — ``revoked`` is preserved
        so a compromised-then-revoked VM cannot reinstate itself by
        continuing to heartbeat.  Returns the updated row, or ``None``
        when the id is unknown.

        ``resources`` is the latest host reading, or ``None`` from an agent that
        reports none. None LEAVES THE STORED VALUES ALONE — it must not blank
        them, because a pre-telemetry agent reconnecting would otherwise erase a
        good reading and the UI would show "unknown" for a VM that is reporting
        fine. Writing it here rather than in a second RPC keeps the heartbeat one
        round trip and one row write, which matters at ~10 s per VM.
        """
        from state_service.models import DeveloperVM

        now = datetime.now(UTC)
        async with self._session_factory() as session:
            existing = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            vm = existing.scalar_one_or_none()
            if vm is None:
                return None

            new_status = vm.enrollment_status
            if new_status in ("pending", "offline"):
                new_status = "online"
            first_connected = vm.first_connected_at or now

            values: dict[str, object] = {
                "last_seen_at": now,
                "enrollment_status": new_status,
                "first_connected_at": first_connected,
            }
            if resources is not None:
                values.update(
                    cpu_pct=resources.get("cpu_pct", 0.0),
                    mem_used_bytes=int(resources.get("mem_used_bytes", 0)),
                    mem_total_bytes=int(resources.get("mem_total_bytes", 0)),
                    disk_used_bytes=int(resources.get("disk_used_bytes", 0)),
                    disk_total_bytes=int(resources.get("disk_total_bytes", 0)),
                    # Stamped from the same ``now`` as last_seen_at so the two can
                    # never disagree about when this VM was last heard from.
                    resources_at=now,
                )

            await session.execute(
                update(DeveloperVM).where(DeveloperVM.id == vm_id).values(**values),
            )
            if resources is not None:
                await self._append_resource_sample(session, vm_id, resources, now)
            await session.commit()
            # Re-fetch the row so the caller gets post-update values
            # (enrollment_status + last_seen_at flipped at the DB).
            refreshed = await session.execute(
                select(DeveloperVM).where(DeveloperVM.id == vm_id),
            )
            return refreshed.scalar_one()

    async def _append_resource_sample(
        self,
        session: AsyncSession,
        vm_id: str,
        resources: dict[str, float],
        now: datetime,
    ) -> None:
        """Append one sample, at most one a minute, keeping one hour.

        Both bounds ride the write rather than a cron: retention that runs on the
        same path as the insert cannot silently stop running, and there is no
        second component to deploy or forget. At one a minute for an hour a VM
        holds ~60 rows, so the whole table stays trivially small.

        The throttle is a CONDITIONAL INSERT rather than read-then-write. Two
        gateways can hold streams for the same VM (a redial before the old stream
        is reaped), and a read-then-write would let both pass the check and write
        two rows for the same minute.
        """
        from state_service.models import VMResourceSample

        cutoff = now - timedelta(seconds=VM_SAMPLE_MIN_INTERVAL_S)
        recent = (
            select(VMResourceSample.id)
            .where(
                VMResourceSample.vm_id == vm_id,
                VMResourceSample.sampled_at > cutoff,
            )
            .limit(1)
        )
        await session.execute(
            sa_insert(VMResourceSample).from_select(
                [
                    "vm_id", "sampled_at", "cpu_pct", "mem_used_bytes",
                    "mem_total_bytes", "disk_used_bytes", "disk_total_bytes",
                ],
                select(
                    # Typed from the target column: an untyped literal renders as
                    # VARCHAR and Postgres refuses to write it into a uuid.
                    literal(vm_id, VMResourceSample.vm_id.type).label("vm_id"),
                    literal(now, VMResourceSample.sampled_at.type).label("sampled_at"),
                    literal(resources.get("cpu_pct", 0.0)).label("cpu_pct"),
                    literal(int(resources.get("mem_used_bytes", 0))),
                    literal(int(resources.get("mem_total_bytes", 0))),
                    literal(int(resources.get("disk_used_bytes", 0))),
                    literal(int(resources.get("disk_total_bytes", 0))),
                ).where(~exists(recent)),
            ),
        )
        await session.execute(
            delete(VMResourceSample).where(
                VMResourceSample.vm_id == vm_id,
                VMResourceSample.sampled_at
                < now - timedelta(seconds=VM_SAMPLE_RETENTION_S),
            ),
        )

    async def list_vm_resource_samples(
        self, vm_id: str,
    ) -> list[VMResourceSample]:
        """This VM's retained samples, oldest first.

        No limit argument: the window IS the retention, so "everything we keep"
        and "the last hour" are the same query, and a caller cannot ask for a
        range that does not exist.
        """
        from state_service.models import VMResourceSample

        async with self._session_factory() as session:
            result = await session.execute(
                select(VMResourceSample)
                .where(VMResourceSample.vm_id == vm_id)
                .order_by(VMResourceSample.sampled_at),
            )
            return list(result.scalars().all())
