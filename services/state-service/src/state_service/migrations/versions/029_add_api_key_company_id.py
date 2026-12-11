"""Add nullable ``company_id`` to ``api_keys`` (bind aic_ tokens to a company).

ADR-041 (RBAC + multi-tenancy), phase 4.3. An ``aic_`` API token now carries tenant
context: the key row records the company it was minted for, validated at request
time so the gateway can stamp ``request.state.company_id``. Cross-service
reference *by value* to ``companies.id`` in ``ai_council_authz`` (no FK, ADR-010).

Nullable so legacy keys backfill to NULL — those keep "no tenant context" (admin
bypass still works; a non-admin legacy key fail-closes on company-scoped routes).
The default MCP/hook key belongs to the platform admin, so it is unaffected.

Revision ID: 029
Revises: 028
Create Date: 2026-06-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "029"
down_revision: str | None = "028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("company_id", postgresql.UUID(as_uuid=False), nullable=True),
    )
    op.create_index("ix_api_keys_company_id", "api_keys", ["company_id"])


def downgrade() -> None:
    op.drop_index("ix_api_keys_company_id", table_name="api_keys")
    op.drop_column("api_keys", "company_id")
