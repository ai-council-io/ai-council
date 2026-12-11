"""Add ``project_friendships`` — symmetric peer links between projects.

A friendship is an unordered pair of projects: consumers (the AI Chat bridge)
list a project's friends to read their code and knowledge base. Symmetry is
structural rather than maintained by two mirrored rows — the single row is
stored under the canonical ordering ``project_a_id < project_b_id``
(``ck_project_friendships_ordered``), so the two directions cannot drift and
the composite primary key doubles as the duplicate guard.

``ix_project_friendships_b`` serves the reverse lookup: the primary-key index
covers ``project_a_id`` only, while ``list_friendly_projects`` matches a
project on either side of the pair.

Revision ID: 037
Revises: 036
Create Date: 2026-07-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "037"
down_revision: str | None = "036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "project_friendships",
        sa.Column(
            "project_a_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "project_b_id",
            postgresql.UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "project_a_id < project_b_id",
            name="ck_project_friendships_ordered",
        ),
    )
    op.create_index(
        "ix_project_friendships_b", "project_friendships", ["project_b_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_friendships_b", table_name="project_friendships")
    op.drop_table("project_friendships")
