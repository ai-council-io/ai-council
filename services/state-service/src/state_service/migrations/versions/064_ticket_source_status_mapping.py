"""What a tracker status MEANS, decided per binding instead of guessed (ADR-112).

A tracker answers one bit about a status — ``is_closed`` — and two cases turn that bit into a
wrong statement about the work: a REJECTED ticket is closed, and a ticket waiting to be
accepted is open. A distilled note then records a feature nobody built, or files shipped work
as pending. The status NAMES that would separate them belong to the installation, not to the
product ("Отклонён", "Won't do", "На приёмке"), so the classification is the operator's and
lives on the binding.

``status_mapping`` is ``{status_id: "open"|"awaiting_acceptance"|"done"|"rejected"}``, keyed by
the tracker's numeric ids: a rename in Redmine must not silently unmap a status the operator
has already classified.

NOT NULL with ``{}`` rather than nullable, and the difference from ``agent_run.refused_tools``
(where NULL means "no run has measured this") is real: there is nothing to measure here. An
empty mapping is the complete, true statement that the operator has classified nothing yet,
and every ticket under it gets the tracker's own answer, marked as the tracker's. So NULL would
buy an ambiguity, not remove one.

No backfill: ``{}`` is exactly what every existing binding means today.

Revision ID: 064
Revises: 063
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "064"
down_revision = "063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_ticket_source",
        sa.Column(
            "status_mapping",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("project_ticket_source", "status_mapping")
