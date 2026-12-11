"""A person's request to review one line, kept until a run starts (ADR-184).

Pressing Review asks review-service for a run. When the line is not analysed yet the answer is a
refusal that orders the analysis, and until 2026-09-29 the rest — "run the branch pass, then ask
again" — lived in the browser tab that pressed. Measured on keycloak !53279: the page ran the pass,
the person moved to another change a minute later, the pass built the line at 06:50:09 and nobody
ever asked for the review. The request now lives here, and the MR sweep serves it.

**One OPEN request per line.** A partial unique index on the line where ``closed_at IS NULL``: a
second press while one is open refreshes it (newer ``requested_at``, the latest refusal), and a
press after it closed opens a new row — the closed ones are the record of what happened.

**Closed, never deleted.** ``closed_because`` says how: ``dispatched`` (a run started, ``run_id``
names it), ``refused`` (review-service refused for a reason no waiting repairs) or ``expired``
(open past its lifetime). The page shows the last closed one for a day, so "your review did not
start, and here is why" reaches the person who asked.

**No foreign key on ``requested_by``.** It records who asked; a user deactivated since does not
make the ask disappear, and the row is not a user's property to cascade.

Revision ID: 072
Revises: 071
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "072"
down_revision: str | None = "071"
branch_labels = None
depends_on = None

_TABLE = "review_request"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "repo_id",
            UUID(as_uuid=False),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("branch", sa.String(512), nullable=False),
        sa.Column("requested_by", sa.String(64), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        # The last refusal: `ReviewNotStarted`'s name and review-service's own sentence.
        sa.Column("last_answer", sa.String(64), nullable=False, server_default=""),
        sa.Column("last_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("last_tried_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_because", sa.String(16), nullable=True),
        sa.Column("run_id", sa.String(64), nullable=False, server_default=""),
        sa.CheckConstraint(
            "closed_because IS NULL OR closed_because IN ('dispatched', 'refused', 'expired')",
            name="ck_review_request_closed_because",
        ),
        sa.CheckConstraint(
            "(closed_at IS NULL) = (closed_because IS NULL)",
            name="ck_review_request_closed_together",
        ),
    )
    op.create_index(
        "ux_review_request_open_line",
        _TABLE,
        ["project_id", "repo_id", "branch"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.create_index(
        "ix_review_request_open_oldest",
        _TABLE,
        ["requested_at"],
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.create_index(
        "ix_review_request_line_closed",
        _TABLE,
        ["project_id", "repo_id", "branch", "closed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_review_request_line_closed", table_name=_TABLE)
    op.drop_index("ix_review_request_open_oldest", table_name=_TABLE)
    op.drop_index("ux_review_request_open_line", table_name=_TABLE)
    op.drop_table(_TABLE)
