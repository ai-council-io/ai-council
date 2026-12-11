"""Separate the event clock from the receipt clock on both ingest tables (AF-93).

`mcp_tool_call.started_at` and `client_hook_event.occurred_at` were documented as the
client's time. For hook events that was never true: the hook body carries
`{session_id, event_type, payload}` and no timestamp at all, so api-gateway stamped
`int(time.time())` on arrival. Forty thousand rows therefore hold a RECEIPT time in a
column read as an event time, and nothing on the row says which.

The visible cost was the lag metric. `ingest_lag_seconds{kind="client_hook_event"}`
measured server-receive minus that same server-issued stamp, so it could only ever see
the gateway→telemetry hop plus the truncation to whole seconds. Live on 2026-08-19:
78.84 s over 163 observations = 0.48 s mean, which is the 0.5 s that flooring a
sub-second value yields, not a delay anybody could act on.

## Two columns, both NULLABLE, and why that is the honest shape

`received_at` (server clock) and `clock_source` (`client` | `receipt`) are added to both
partitioned tables. Existing rows are NOT backfilled: `received_at = occurred_at` would
assert the event arrived the instant it happened — the exact false claim this migration
removes — and `clock_source = 'receipt'` would be a guess about `mcp_tool_call`, whose
stamps really are client-side. NULL means "written before the service recorded this",
the tri-state the follow-up detector (AF-5) and the access aggregate (AF-24) already use.

Nullable also keeps the migration cheap on a large install: ADD COLUMN without a
default rewrites nothing, and no constraint has to scan a partition. The CHECK is added
NOT VALID for the same reason — every existing row is NULL, which it would accept
anyway, so validating them buys nothing but a scan.

## Not a fingerprint concern

Neither column takes part in the day fingerprint of `knowledge_access_day` — that is
`(count, sum of ids)` per source — and no existing column is rewritten here, so the
operational rule from migration 014 (a migration that rewrites delivery columns in place
must clear `knowledge_access_day`) does not apply and the ledger is left alone.

Revision ID: 015
Revises: 014
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None

#: Restated here rather than imported: a migration must keep describing the schema it
#: actually wrote, even after the application's enum grows a third member.
_CLOCK_SOURCES = ("client", "receipt")

_TABLES = ("mcp_tool_call", "client_hook_event")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.add_column(
            table,
            sa.Column("clock_source", sa.String(16), nullable=True),
        )
        values = ", ".join(f"'{value}'" for value in _CLOCK_SOURCES)
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_clock_source "  # noqa: S608
            f"CHECK (clock_source IS NULL OR clock_source IN ({values})) NOT VALID",
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT ck_{table}_clock_source")
        op.drop_column(table, "clock_source")
        op.drop_column(table, "received_at")
