"""Which reading of a tracker wrote each ticket record, and which one a binding is polled with (ADR-173).

The sweep reads a ticket when its ``updated_on`` moves (ADR-056). So when the adapter starts to
read more of a tracker — GitHub's closing events, 2026-09-28: which pull request or commit
closed an issue — only tickets that change afterwards would ever carry it. The five closed
keycloak issues of impediment 385656f0 never change again.

* ``ticket_record.reading_version`` — the ticketing adapter's ``reading_version`` that produced
  the record's fingerprint. Every row written before this migration was written by each
  provider's first reading, which is version 0 — hence the default. The sweep reads again, a
  bounded slice per pass, the records below the version the adapter reads with now; the index
  serves that slice (oldest first) without reading the binding whole.
* ``project_ticket_source.reading_version`` — the reading the binding's last poll used. NULL
  until a poll says: the count of records waiting to be read again is unknown until then, and
  unknown is not zero.

The downgrade drops both. What it loses is which records were already read again; code that
predates this has no reader for it.

Revision ID: 071
Revises: 070
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "071"
down_revision: str | None = "070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ticket_record",
        sa.Column("reading_version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "ix_ticket_record_source_reading_updated",
        "ticket_record",
        ["source_id", "reading_version", "updated_on"],
    )
    op.add_column(
        "project_ticket_source",
        sa.Column("reading_version", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("project_ticket_source", "reading_version")
    op.drop_index("ix_ticket_record_source_reading_updated", "ticket_record")
    op.drop_column("ticket_record", "reading_version")
