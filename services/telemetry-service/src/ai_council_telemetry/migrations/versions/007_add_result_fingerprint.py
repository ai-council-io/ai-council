"""Add ``result_fingerprint`` to ``mcp_tool_call`` (AM-2.1.a).

`args_fingerprint` describes what a tool was ASKED for. Nothing described what it
DELIVERED, so no query over this table can separate a call that returned the
entry the agent needed from one that returned nothing. That gap blocks the
knowledge lifecycle, the response-budget work and the curator signal alike.

Nullable, so existing rows stay as they are with no DML: a row written before
this column existed genuinely has no measurement of its result, and NULL says
exactly that. Defaulting it to `{}` would claim the answer was measured and found
empty — a fabricated fact of the sort this program keeps stamping out.

`mcp_tool_call` is month-partitioned; ``ADD COLUMN`` on the partitioned parent
cascades to every partition in PostgreSQL (same as 006).

No index: the column is read as a payload alongside a row already selected by
time, tool or company, never used as a filter on its own. AM-2.3 builds the
aggregate that IS queried by identifier.

Revision ID: 007
Revises: 006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_tool_call",
        sa.Column("result_fingerprint", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("mcp_tool_call", "result_fingerprint")
