"""Record whether an ingest/distill run needed a self-correction.

The self-correction mechanism (one retry carrying the model its own error) was built against an
LLM path this product keeps switched off, so its metric could never fill. It now sits on the
substrate that actually runs LLM work — the host agent-job-worker — and these two columns are
where the metric lands: beside the run it describes, in the journal an administrator already
opens, rather than in a new telemetry subsystem built for a single number.

## Why nullable rather than DEFAULT false

A row written before these columns existed genuinely has no measurement, and NULL says exactly
that. `DEFAULT false` would claim "measured, no correction was needed" for the entire history —
a fabricated fact, and the same one migration 007 declined to write when it left
`result_fingerprint` NULL for rows predating the extractor.

`corrected` is the signal ("the retry earned its extra pass"); `attempts` is the price. They are
separate because a retry COUNT reads 2 both when the correction worked and when it did not, so
it cannot tell a working self-correction from a broken one.

Revision ID: 048
Revises: 047
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "048"
down_revision = "047"
branch_labels = None
depends_on = None

_TABLES = ("document_ingest_run", "ticket_ingest_run")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("corrected", sa.Boolean(), nullable=True))
        op.add_column(table, sa.Column("attempts", sa.Integer(), nullable=True))


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "attempts")
        op.drop_column(table, "corrected")
