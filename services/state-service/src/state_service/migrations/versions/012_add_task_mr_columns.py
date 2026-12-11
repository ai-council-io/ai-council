"""Add MR (Merge / Pull Request) tracking columns to ``task`` (T1.9.a, ADR-024).

Five new NULL-able columns wired to two callers:

* P8.5 (Create MR UX) — after ``ForgeAdapter.create_mr`` returns,
  state-service ``SetTaskMR`` RPC stamps ``mr_provider_id`` /
  ``mr_web_url`` / ``mr_target_branch`` and flips ``mr_state`` to
  ``open``.
* T1.9.b (``task_mr_poll`` Temporal sweep) — refreshes ``mr_state``
  (open → merged | closed | locked) on every cycle and stamps
  ``mr_last_polled_at`` so future telemetry can spot stuck rows.

Why all NULL-able:
- A task spends most of its life pre-submitted with no MR; storing
  empty strings instead would muddy "no MR yet" with "MR exists but
  the URL is blank" (e.g. self-hosted GitLab without web_url surfaced).
- Existing rows naturally backfill to NULL — no DML needed.

Why ``mr_provider_id`` is VARCHAR not int:
- GitLab's MR identifier is a numeric ``iid`` per project; GitHub's PR
  identifier is a number today and a node-id tomorrow. A single VARCHAR
  column accommodates both without a provider-conditional schema.

Why CHECK on ``mr_state`` rather than ENUM:
- Same evolvability trade-off as migrations 007/008/010/011: CHECK vocab
  can be expanded in-place; Postgres ENUM values require ``ALTER TYPE``
  dances. The vocabulary is fixed by the forge ``ForgeMRState`` proto
  enum, so the CHECK is purely a safety net against corrupted writes.

Revision ID: 012
Revises: 011
Create Date: 2026-04-24

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "012"
down_revision: str | None = "011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_MR_STATE_CHECK = (
    "mr_state IS NULL OR mr_state IN ('open', 'merged', 'closed', 'locked')"
)


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("mr_provider_id", sa.String(255), nullable=True),
    )
    op.add_column(
        "task",
        sa.Column("mr_state", sa.String(32), nullable=True),
    )
    op.add_column(
        "task",
        sa.Column("mr_web_url", sa.String(1024), nullable=True),
    )
    op.add_column(
        "task",
        sa.Column("mr_target_branch", sa.String(255), nullable=True),
    )
    op.add_column(
        "task",
        sa.Column(
            "mr_last_polled_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_check_constraint("ck_task_mr_state", "task", _MR_STATE_CHECK)


def downgrade() -> None:
    op.drop_constraint("ck_task_mr_state", "task", type_="check")
    op.drop_column("task", "mr_last_polled_at")
    op.drop_column("task", "mr_target_branch")
    op.drop_column("task", "mr_web_url")
    op.drop_column("task", "mr_state")
    op.drop_column("task", "mr_provider_id")
