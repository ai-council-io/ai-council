"""Close phantom ``agent_session`` rows accumulated before the sweeper landed.

Revision ID: 005
Revises: 004

Rationale
---------
Before the ``CloseStaleSessionsWorkflow`` Temporal schedule and the
SessionEnd-hook → session-close wiring, the only way an
``agent_session`` row got ``ended_at`` was the in-memory mcp-server
30-min heartbeat scanner. Any mcp-server crash or restart between
the last activity and the next scan tick left rows dangling forever
with ``ended_at IS NULL``.

By the time this migration ships, production-like environments have
accumulated 10–50 such phantoms (verified on dev: 12 rows from
2026-04-29 alive on 2026-05-01). They pollute the «MCP Live» dashboard
and inflate any future operational alert that watches «active sessions».

This is a one-shot data fix: any row that has been inactive for
more than 6 hours is, by definition, not actually live. We close it
with ``ended_at = last_activity_at`` to keep the timeline accurate.
The 6-hour cutoff is conservative — it is well past the 60-minute
sweeper window that will keep things tidy from now on.

Downgrade is a no-op: NULL-ifying ``ended_at`` for these rows would
re-introduce the bug we just fixed and wouldn't restore any real
information (the timestamps were never written).
"""
from __future__ import annotations

from alembic import op

revision = "005"
down_revision = "004"


def upgrade() -> None:
    op.execute(
        """
        UPDATE agent_session
           SET ended_at = last_activity_at
         WHERE ended_at IS NULL
           AND last_activity_at < NOW() - INTERVAL '6 hours'
        """,
    )


def downgrade() -> None:
    """No-op: re-opening these rows would re-introduce the phantom bug."""
