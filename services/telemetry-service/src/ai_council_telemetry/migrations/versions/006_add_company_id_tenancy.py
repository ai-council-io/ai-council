"""Add nullable ``company_id`` tenancy column + index to telemetry event tables.

ADR-041 (RBAC + multi-tenancy), phase 1.3. ``mcp_tool_call``, ``agent_session`` and
``client_hook_event`` gain a ``company_id`` UUID — a cross-service reference *by
value* to ``companies.id`` in the ``ai_council_authz`` database (no foreign key,
mirroring the existing soft ``project_id`` / ``user_id`` columns).

Nullable so existing rows backfill to NULL with no DML. It is stamped on ingest
in phase 7.4, where ``read_path`` also begins filtering by it — that is what closes
the «MCP Live» cross-company leak (a company must not see another company's
sessions/tool-calls). The per-table index supports that filter.

``mcp_tool_call`` and ``client_hook_event`` are month-partitioned: ``ADD COLUMN``
on the partitioned parent and ``CREATE INDEX`` (a partitioned index) both cascade
to all partitions in PostgreSQL.

Revision ID: 006
Revises: 005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "006"
down_revision = "005"

_TENANT_TABLES: tuple[str, ...] = (
    "mcp_tool_call",
    "agent_session",
    "client_hook_event",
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
