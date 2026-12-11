"""Add ``projects.last_polled_sha`` for commit-poll workflow (T1.8.a, ADR-024).

The upcoming ``ProjectMainPollSweepWorkflow`` (T1.8.b) polls each forge-origin
project every 5 minutes via ``forge-service.PollSince(since_sha=...)``. The
``since_sha`` watermark needs to survive process restarts and workflow
rotations, so it lives alongside the project row in Postgres rather than in
workflow state.

Semantics:

* ``NULL`` — never polled yet (first sweep baselines to tip commit without
  triggering re-analysis; ADR-027 says backfill belongs to the nightly batch).
* non-NULL — last commit SHA successfully processed; next ``PollSince``
  passes this as the ``since_sha`` filter.

``provider='local'`` rows keep ``last_polled_sha = NULL`` forever — the sweep
activity filters them out before calling the forge adapter. No CHECK
constraint couples provider and the column: legacy rows migrating to
forge-identity (T2.4 CLI) should simply stay ``NULL`` until the first sweep.

Revision ID: 009
Revises: 008
Create Date: 2026-04-23

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "009"
down_revision: str | None = "008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 64 char cap accommodates SHA-256 hex (GitHub uses SHA-1 today, SHA-256
    # experimentally — the extra headroom is free and future-proofs the column).
    op.add_column(
        "projects",
        sa.Column("last_polled_sha", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("projects", "last_polled_sha")
