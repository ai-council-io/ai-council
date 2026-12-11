"""The GDPR deletion audit gets its own table, and stops inventing a session (AF-114).

The cascade wrote its audit row into `client_hook_event` with
`session_id = f"gdpr-delete-{user_id}"`. No session by that name has ever existed, and
three things followed from the fabrication:

1. the row joined every session-scoped read as a session nobody ran;
2. its `user_id` was deliberately NULL ("the audit is not attributable"), so it could
   not be joined to anything anyway — a fabricated key that bought nothing;
3. the deleted user's UUID was carried in a TEXT column, minted by the very cascade
   whose job was to purge that UUID from the database.

`_record_context_delivery` already refuses to write a delivery under a session it
cannot name. This is the same rule applied to the writer that had most reason to
break it.

## And why a table rather than an honest flag on the old one

`client_hook_event` is month-partitioned and is the table retention will eventually
drop. A legal record of an erasure is exactly what must NOT disappear on a schedule.
Keeping it there would mean the audit outlives the data it describes only until the
first retention pass — which is the moment somebody would want it.

The table is small (one row per erasure), unpartitioned, and outside every telemetry
retention path by construction.

## What happens to the rows that exist

Moved, not dropped: an audit record is the one thing here that may not be lost. On
the reference stand there are none, and on any install there are as many as there
have been erasures.

Revision ID: 018
Revises: 017
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "018"
down_revision = "017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "data_deletion_audit",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        # The subject of the erasure and whoever asked for it. Kept as UUID columns
        # rather than inside a text key: this is the record that must survive the
        # cascade, and a UUID in its own typed column is a fact, while a UUID pasted
        # into a session name is a string that merely looks like one.
        sa.Column("target_user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column(
            "requested_by_user_id", postgresql.UUID(as_uuid=False), nullable=True,
        ),
        sa.Column("deleted_tool_calls", sa.Integer(), nullable=False),
        sa.Column("deleted_sessions", sa.Integer(), nullable=False),
        sa.Column("deleted_outcomes", sa.Integer(), nullable=False),
        sa.Column("deleted_hook_events", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ix_data_deletion_audit_target", "data_deletion_audit", ["target_user_id"],
    )

    # Carry over whatever the old shape recorded. `payload->>` because the row was a
    # hook event: the counts were stringified to fit a `map<string, string>` payload,
    # which is itself a symptom of the wrong home.
    op.execute(
        """
        INSERT INTO data_deletion_audit (
            deleted_at, target_user_id, requested_by_user_id,
            deleted_tool_calls, deleted_sessions, deleted_outcomes,
            deleted_hook_events
        )
        SELECT
            occurred_at,
            (payload->>'target_user_id')::uuid,
            NULLIF(payload->>'requested_by', '')::uuid,
            COALESCE((payload->>'deleted_tool_calls')::int, 0),
            COALESCE((payload->>'deleted_sessions')::int, 0),
            COALESCE((payload->>'deleted_outcomes')::int, 0),
            COALESCE((payload->>'deleted_hook_events')::int, 0)
        FROM client_hook_event
        WHERE event_type = 'user_data_deleted'
          AND payload->>'target_user_id' IS NOT NULL
        """,
    )
    op.execute("DELETE FROM client_hook_event WHERE event_type = 'user_data_deleted'")


def downgrade() -> None:
    # Deliberately one-way for the ROWS. Rebuilding them as hook events would have to
    # re-invent the `gdpr-delete-<uuid>` session this migration exists to abolish, and
    # writing a UUID back into a text key to satisfy a downgrade is not a trade worth
    # making. The table goes; what it held stays gone.
    op.drop_index("ix_data_deletion_audit_target", table_name="data_deletion_audit")
    op.drop_table("data_deletion_audit")
