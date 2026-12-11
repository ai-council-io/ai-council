"""Add ``ON DELETE CASCADE`` to ``analysis_jobs.project_id``.

The original ``analysis_jobs`` table (migration 001) declared the FK to
``projects.id`` without a database-level cascade. The model carried a
SQLAlchemy-level ``relationship(cascade="all, delete-orphan")`` which
covers ORM-driven session.delete(parent) flows, but the new admin
"Delete project" path issues a raw ``DELETE FROM projects WHERE id = $1``
through ``state-service.delete_project``, and the DB rejected it with a
foreign-key violation when any analysis_job referenced the project.

This migration backfills the DB-level cascade so the same DELETE
statement now removes the parent row and lets PostgreSQL drop the
dependent analysis_jobs in one transaction.

The corresponding ``ondelete="CASCADE"`` was added to ``AnalysisJob``
in models.py — kept in sync here.

Revision ID: 016
Revises: 015
Create Date: 2026-04-29

"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "016"
down_revision: str | None = "015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_FK_NAME = "analysis_jobs_project_id_fkey"
_TABLE = "analysis_jobs"


def upgrade() -> None:
    # PostgreSQL does not support ALTER CONSTRAINT … ON DELETE …, so the
    # FK must be dropped and recreated with the new behaviour.
    op.drop_constraint(_FK_NAME, _TABLE, type_="foreignkey")
    op.create_foreign_key(
        _FK_NAME,
        _TABLE,
        "projects",
        ["project_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(_FK_NAME, _TABLE, type_="foreignkey")
    op.create_foreign_key(
        _FK_NAME,
        _TABLE,
        "projects",
        ["project_id"],
        ["id"],
    )
