"""Merge-request watching carries the moment it was enabled, not a boolean (Step 6).

``projects.mr_watch_enabled_at`` — NULL means nobody asked for this project's merge
requests to be reviewed; a timestamp means somebody did, AT that instant.

**Why one nullable timestamp rather than a boolean plus a watermark.** Enabling on a
repository with a hundred open merge requests must not queue a hundred reviews, so the
sweep considers only requests opened after the moment watching began — that moment IS
the watermark. Two fields could disagree, and the disagreement has no honest repair: a
boolean flipped by hand leaves nothing to write into the timestamp, and a timestamp
without the boolean cannot express "watched, then switched off".

**Why a column rather than a key in ``projects.settings`` (ADR-035).** That precedent
governs config read per project while analysing that project; `analysis_sources` is
exactly that shape. This value is read by a LISTING across every project on every sweep
fire — the shape `last_polled_sha` established in migration 009 — and a JSONB predicate
would work while indexing nothing. The partial index below is the reason the column
exists: sweeps are frequent and the watched set is expected to be small.

Existing rows get NULL, which is the correct history: watching did not exist before this
migration, so no project was being watched. Nothing is derived and nothing is guessed —
unlike migration 056, there is no prior field whose meaning has to be carried across.

Revision ID: 057
Revises: 056
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "057"
down_revision = "056"
branch_labels = None
depends_on = None

_TABLE = "projects"
_COLUMN = "mr_watch_enabled_at"
_INDEX = "ix_projects_mr_watch_enabled_at"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(_COLUMN, sa.DateTime(timezone=True), nullable=True),
    )
    # PARTIAL, and that is the point rather than a micro-optimisation: the sweep's
    # question is "which projects are watched", the answer is expected to be a small
    # fraction of the table, and an index over every NULL would be the rows the query
    # never wants.
    op.create_index(
        _INDEX, _TABLE, [_COLUMN], unique=False,
        postgresql_where=sa.text(f"{_COLUMN} IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    op.drop_column(_TABLE, _COLUMN)
