"""Retention exists, and it keeps a journal so the freeze rule can tell why (AF-95).

Two defects, and the second only becomes fixable once the first is.

## Nothing has ever dropped a partition

Migration 001 announced an ``ArchiveOldPartitionsWorkflow`` "in the orchestrator
(phase 0.F)". It was never written. `mcp_tool_call` and `client_hook_event` are
month-partitioned and grow without bound — 73 729 rows over four months on the
reference stand — while every module downstream reasons as though retention were
already running: the access aggregate exists *because* "the source is destroyed on a
schedule", and the follow-up aggregate says a day whose partition has been dropped
"keeps the row it was last given".

## `ensure_monthly_partitions` resurrects what retention removes

It creates the PREVIOUS month on every startup. So a partition dropped by retention
comes back — empty — at the next restart in the following month, and an empty
partition is indistinguishable from a live one that simply had no traffic.

That is not a cosmetic problem: ADR-066 border 1 names this resurrection as one
reason the aggregates must freeze **every** vanished day, since "a dropped-and-
recreated empty partition looks exactly like a live one".

## The journal, not the catalogue

A row per archived partition, written in the same transaction as the DROP. The
catalogue answers "does this partition exist", which is the question the resurrection
made useless; the journal answers "did WE remove it", which is what
`ensure_monthly_partitions` needs in order to stop putting it back.

## What this deliberately does NOT do

It does not add an "archived" reason to the freeze rule. Retention's window is floored
above `RECONCILE_HORIZON_DAYS` (see `archive_old_partitions`), so retention can never
take a day the aggregates might still recompute — which leaves ERASURE as the only way
a day inside the horizon loses its raw rows. A branch for the other case would be a
category that cannot fire, and the freeze rule itself is unchanged.

Revision ID: 019
Revises: 018
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telemetry_partition_archive",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        # The parent table and the partition that was removed. Both, because the
        # partition name encodes the month and the parent, and re-deriving either from
        # the other is a parser nobody needs.
        sa.Column("parent_table", sa.Text(), nullable=False),
        sa.Column("partition_name", sa.Text(), nullable=False),
        # First day of the month it covered — the value the freeze rule compares days
        # against, kept as a DATE rather than parsed back out of the name.
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False),
        # How much went. A retention pass that removed nothing and one that removed a
        # million rows must not look the same afterwards.
        sa.Column("rows_dropped", sa.BigInteger(), nullable=False, server_default="0"),
        sa.UniqueConstraint(
            "parent_table", "partition_name", name="uq_partition_archive_name",
        ),
    )
    op.create_index(
        "ix_partition_archive_month", "telemetry_partition_archive", ["month"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_partition_archive_month", table_name="telemetry_partition_archive",
    )
    op.drop_table("telemetry_partition_archive")
