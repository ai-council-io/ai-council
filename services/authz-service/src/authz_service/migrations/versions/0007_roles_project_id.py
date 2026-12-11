"""Tie roles to a project (ADR-041, phase 6.2)

Add ``roles.project_id``: a role may belong to a single project (its grants
auto-scope to that project), or be *global* (company-wide) when the column is
the empty string. Like ``permissions.scope_id`` it is NOT NULL DEFAULT '' so the
uniqueness key can include it — Postgres treats NULLs as distinct, which would
otherwise let two global roles share a name. The per-company role-name UNIQUE
therefore widens from ``(company_id, name)`` to ``(company_id, project_id,
name)``, letting the same short name (e.g. "Developer") exist under different
projects while still forbidding duplicates within one project (or among global
roles, where project_id = '').

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "roles",
        sa.Column(
            "project_id",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.drop_constraint("uq_roles_company_name", "roles", type_="unique")
    op.create_unique_constraint(
        "uq_roles_company_project_name", "roles", ["company_id", "project_id", "name"],
    )
    op.create_index(
        "ix_roles_company_project", "roles", ["company_id", "project_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_roles_company_project", table_name="roles")
    op.drop_constraint("uq_roles_company_project_name", "roles", type_="unique")
    op.create_unique_constraint(
        "uq_roles_company_name", "roles", ["company_id", "name"],
    )
    op.drop_column("roles", "project_id")
