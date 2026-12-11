"""Record what never arrived, and make re-sending safe (AF-94).

Two halves of one decision. The dispatcher now RETRIES a failed flush instead of
dropping the batch, which turns an at-most-once transport into an at-least-once one —
and an at-least-once transport without a dedup key trades silent loss for silent
duplication. For an instrument the second lie is no better than the first, so
`mcp_tool_call` gains an idempotency key and the insert becomes ON CONFLICT DO NOTHING.
Whatever is lost anyway lands in `ingest_gap`, below.

## The idempotency key

`event_id` is assigned by the producer when the event is QUEUED, not when it is sent,
so every retry of the same event carries the same key. The unique index is
`(event_id, started_at)` because a unique index on a partitioned table must contain the
partition key; NULLs do not collide, so rows from a producer that predates the field
keep working unchanged instead of being refused.

## The gap table

The mcp-server dispatcher dropped a whole batch on the first flush error and dropped
new events on queue overflow, incrementing `ai_council_mcp_dispatcher_events_dropped_
total` and nothing else. That counter lives in the producer's Prometheus registry: it
is invisible to `GetToolUsage`, to the weekly report, to the panels, and it carries no
tenant, so none of them could have shown it even if they had reached for it.

The consequence is the shape this program keeps finding: a week that lost half its
tool calls is indistinguishable from a quiet week — "empty" and "failed" wearing the
same face (AM-1.6.b), one hop upstream of where that was fixed for readers.

## Why a table and not a column

A gap belongs to no row: the rows it describes do not exist. Attaching a marker to a
neighbouring event would attribute the loss to whatever happened to arrive next, and
would vanish entirely when the loss is the LAST thing a producer manages to say.

Not partitioned, deliberately. `mcp_tool_call` is partitioned because it is bulk
evidence that retention will eventually drop; this table is a handful of rows a year
describing the times that evidence is incomplete, and it must outlive the partitions
it talks about — the same reasoning that keeps `knowledge_access_daily` unpartitioned.

## `first_at` / `last_at` are EVENT times

Not "when we gave up". A window query asks "are the numbers I am showing complete",
and that is answered by whether a gap overlaps the window the events fell in. Both are
nullable: a producer can lose events it never managed to stamp.

Revision ID: 016
Revises: 015
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_tool_call",
        sa.Column("event_id", postgresql.UUID(as_uuid=False), nullable=True),
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_mcp_tool_call_event_id "
        "ON mcp_tool_call (event_id, started_at)",
    )

    op.create_table(
        "ingest_gap",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        # Which producer lost them. One value today (`mcp_dispatcher`); named rather
        # than assumed so a second producer does not have to be told apart by guessing.
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("event_count", sa.Integer(), nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
    )
    # The read path asks "what was lost in this window, for this tenant", and answers
    # it on the event axis — see the module docstring for why not `reported_at`.
    op.create_index("ix_ingest_gap_last_at", "ingest_gap", ["last_at", "company_id"])


def downgrade() -> None:
    op.drop_index("ix_ingest_gap_last_at", table_name="ingest_gap")
    op.drop_table("ingest_gap")
    op.execute("DROP INDEX IF EXISTS ux_mcp_tool_call_event_id")
    op.drop_column("mcp_tool_call", "event_id")
