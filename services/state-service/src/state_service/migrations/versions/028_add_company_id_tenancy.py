"""Add nullable ``company_id`` tenancy column + index to tenant-scoped tables.

ADR-041 (RBAC + multi-tenancy), phase 1.2. Every row that belongs to a company gains
a ``company_id`` UUID. It is a cross-service reference *by value* to
``companies.id`` in the ``ai_council_authz`` database — there is deliberately no
foreign key (database-per-service, ADR-010), mirroring how forge-service rows
reference ``users.id``.

All columns are nullable so existing rows backfill to NULL with no DML here; the
default-company backfill + NOT-NULL tightening happen in phase 1.4 once the authz
default company exists. A per-table ``ix_<table>_company_id`` index supports the
company-scoped filtering added at the gateway in phase 3.

Revision ID: 028
Revises: 027
Create Date: 2026-06-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "028"
down_revision: str | None = "027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Tenant-scoped tables (ADR-041 §3.3). ``users`` is intentionally absent — it is
# a global entity linked to companies only through ``company_members`` in the
# authz service.
_TENANT_TABLES: tuple[str, ...] = (
    "projects",
    "analysis_jobs",
    "audit_log",
    "user_oauth_token",
    "forge_installation",
    "developer_vm",
    "vm_agent_token",
    "task",
    "chat_messages",
    "conversations",
    "conversation_messages",
)


def upgrade() -> None:
    for table in _TENANT_TABLES:
        op.add_column(
            table,
            sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
        )
        op.create_index(f"ix_{table}_company_id", table, ["company_id"])


def downgrade() -> None:
    for table in _TENANT_TABLES:
        op.drop_index(f"ix_{table}_company_id", table_name=table)
        op.drop_column(table, "company_id")
