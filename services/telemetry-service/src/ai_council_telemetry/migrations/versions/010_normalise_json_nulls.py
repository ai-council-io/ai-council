"""Normalise JSON `null` to empty containers in the two new columns (AM-2.3.b).

`result_fingerprint` (007) and `delivered_knowledge` (008) were written through a
converter that returned Python `None` when there was nothing to record. SQLAlchemy's
JSONB maps `None` to JSON `null` rather than SQL NULL, so those rows ended up in a
fourth state that means nothing: not "never measured" (SQL NULL, on rows predating
the column) and not "measured, nothing to record" (`{}` / `[]`).

It also breaks SQL over the column: `jsonb_array_elements_text` on a JSON null
raises "cannot extract elements from a scalar", which is exactly how this surfaced —
the reconciliation query for the access aggregate refused to run.

The converter now writes the empty container. This migration fixes the rows already
written that way; SQL NULLs are left alone, because those really were never measured.

Revision ID: 010
Revises: 009
"""

from __future__ import annotations

from alembic import op

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE mcp_tool_call SET result_fingerprint = '{}'::jsonb "
        "WHERE result_fingerprint IS NOT NULL "
        "AND jsonb_typeof(result_fingerprint) = 'null'",
    )
    op.execute(
        "UPDATE mcp_tool_call SET delivered_knowledge = '[]'::jsonb "
        "WHERE delivered_knowledge IS NOT NULL "
        "AND jsonb_typeof(delivered_knowledge) = 'null'",
    )


def downgrade() -> None:
    """Deliberately not reversible.

    Turning an empty container back into JSON `null` would restore a state that
    means nothing. Nothing depends on that state, so there is nothing to restore.
    """
