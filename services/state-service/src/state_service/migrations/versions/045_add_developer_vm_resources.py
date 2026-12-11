"""developer_vm host resources — the latest reading, so pressure is visible

Revision ID: 045
Revises: 044
Create Date: 2026-08-10

`AgentHeartbeat` has carried `cpu_pct`, `mem_used_bytes` and `disk_used_bytes`
since T3.5.b, described in the proto as a "coarse resource signal for the
Developer VMs UI". Nothing ever consumed them: the agent hardcoded zeros,
agent-gateway read only `vm_host` off the frame, and the VM page rendered none of
it. A field declared for a UI, filled with zeros, dropped by its consumer.

The cost surfaced on 2026-08-10. council-vm-laptop ran to 95 % of a 39 GB disk;
a live task could not build its stack and reported itself blocked with no
explanation available to anyone — not the admin, not the user in the task. The
disk figure was the one number that would have said so, and it existed in the
protocol the whole time.

`resources_at` is the discriminator, and the reason every column is nullable:
NULL means this VM has never reported a reading — an agent predating the
telemetry, or one that has not heartbeat since the upgrade. That is a different
fact from "0 %" and a UI must not render it as one. A zero in any other column
NEXT TO a non-NULL `resources_at` is a genuine measurement: an idle box really
does report 0 % CPU, which is why presence, not value, carries "unknown".

No backfill is possible or wanted — there is no history to reconstruct. Every row
starts NULL and hydrates on its VM's next heartbeat, within ~10 s of the agent
reconnecting.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "045"
down_revision = "044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "developer_vm", sa.Column("cpu_pct", sa.Float(), nullable=True),
    )
    op.add_column(
        "developer_vm", sa.Column("mem_used_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "developer_vm", sa.Column("mem_total_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "developer_vm", sa.Column("disk_used_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "developer_vm", sa.Column("disk_total_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "developer_vm",
        sa.Column("resources_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    for column in (
        "resources_at",
        "disk_total_bytes",
        "disk_used_bytes",
        "mem_total_bytes",
        "mem_used_bytes",
        "cpu_pct",
    ):
        op.drop_column("developer_vm", column)
