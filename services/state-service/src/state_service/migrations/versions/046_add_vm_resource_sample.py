"""vm_resource_sample — one hour of host readings, one sample a minute

Revision ID: 046
Revises: 045
Create Date: 2026-08-10

Migration 045 stores the LATEST reading on `developer_vm`, which answers "is this
VM in trouble right now". It cannot answer the question an operator actually asks
next: was this sudden, or has it been climbing all afternoon? A single value makes
a full disk look like an event when it is usually a trend.

Deliberately small. The heartbeat arrives every ~10 s, which would be 8640 rows
per VM per day — a time series nobody asked for and everybody would have to prune.
The retained window is ONE HOUR at ONE SAMPLE PER MINUTE, so a VM holds at most
~60 rows and the whole table stays in cache. That is enough to see the shape of
the last hour, which is the window in which a stand fills a disk.

Both bounds are enforced in `StateRepository.update_developer_vm_last_seen`, not
by a cron: the insert is conditional on no sample existing within the last minute,
and the same call prunes anything past the hour. Retention that rides the write
cannot silently stop running, and there is no second component to deploy.

`sampled_at` is not unique — a clock step backwards must not raise, it should just
land a row. The (vm_id, sampled_at) index serves both the throttle probe and the
read, which are the only two queries this table has.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "046"
down_revision = "045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vm_resource_sample",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "vm_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("developer_vm.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False),
        # Nullable for the same reason as on developer_vm: a reporting VM can
        # still fail to read one metric (no /proc/meminfo), and NULL says
        # "unknown" where 0 would invent a measurement.
        sa.Column("cpu_pct", sa.Float(), nullable=True),
        sa.Column("mem_used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("mem_total_bytes", sa.BigInteger(), nullable=True),
        sa.Column("disk_used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("disk_total_bytes", sa.BigInteger(), nullable=True),
    )
    # Serves the throttle probe ("any sample in the last minute?"), the prune
    # ("anything past the hour?") and the read ("this VM's last hour, in order").
    op.create_index(
        "ix_vm_resource_sample_vm_time",
        "vm_resource_sample",
        ["vm_id", "sampled_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_vm_resource_sample_vm_time", table_name="vm_resource_sample")
    op.drop_table("vm_resource_sample")
