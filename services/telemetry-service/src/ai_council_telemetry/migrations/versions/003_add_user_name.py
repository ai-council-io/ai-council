"""Add user_name column to agent_session.

Revision ID: 003
Revises: 001
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "001"


def upgrade() -> None:
    op.add_column("agent_session", sa.Column("user_name", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_session", "user_name")
