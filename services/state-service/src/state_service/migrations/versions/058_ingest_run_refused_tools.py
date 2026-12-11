"""Both ingest journals record the tools their agent reached for and did not get.

``ticket_ingest_run.refused_tools`` and ``document_ingest_run.refused_tools`` — the
names an ADR-055 host job asked for and was denied, as the runner observed them in the
agent's own output.

**Why this is worth a column.** Closing the tool surface stops an unattended agent
improvising on the operator's disk — measured 2026-09-08, when a ticket-distill run
wrote a scratch file into an unrelated repository and another hand-built an
authenticated request with the token it had been handed. But closing it does not stop
the agent NEEDING something, and an agent that cannot improvise returns a thinner
answer that looks exactly like a good one. Without this column the two states are
indistinguishable from outside, and the quieter one wins by default.

**Why NULLABLE, exactly like ``corrected`` beside it.** The first cut of this migration
made it NOT NULL with an empty default, reasoning that an empty list and "nobody looked"
both read as "nothing was refused". That reasoning was wrong, and the panel proved it on
the first live load: with 104 historical rows backfilled to `{}` the admin screen said
"across 104 runs, no agent asked for a capability its job does not grant" — a claim about
104 runs nothing had ever measured. Two states that must be told apart were given one
value, which is the exact defect this whole column exists to end.

So: NULL means the run predates the measurement, `{}` means the runner looked and the
agent was refused nothing. The denominator on the panel counts only rows that could have
answered.

Revision ID: 058
Revises: 057
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "058"
down_revision = "057"
branch_labels = None
depends_on = None

_COLUMN = "refused_tools"
_TABLES = ("ticket_ingest_run", "document_ingest_run")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(_COLUMN, ARRAY(sa.String()), nullable=True),
        )
    # No index. The one reader is the admin System Health page, which asks for the most
    # recent runs and filters in Python — `started_at` is already indexed on both tables
    # and is what bounds that scan. An index on an array column whose overwhelming
    # majority is empty would cost writes on every run to serve no query.


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, _COLUMN)
