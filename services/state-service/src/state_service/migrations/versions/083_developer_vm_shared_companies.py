"""``developer_vm.shared_company_ids``: the companies whose members may run tasks on a machine (RN-D21).

The local agent the installer registers is for the team, so it is open to the default company from
its first moment; a developer's own VM is open to none. Machines the installer registered before
this column existed get the default company now, once — after this a platform admin owns the set,
and an admin who closes the machine to every company is not overridden by anything that runs later.

The default company is the one ``AI_COUNCIL_DEFAULT_COMPANY_ID`` names, as for every other service.

Revision ID: 083
Revises: 082
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, UUID

revision: str = "083"
down_revision: str | None = "082"
branch_labels: str | None = None
depends_on: str | None = None

#: The same fallback as ``state_service.config.Settings.default_company_id``.
_DEFAULT_COMPANY_ID = "00000000-0000-0000-0000-000000000001"

OPEN_THE_LOCAL_AGENT = (
    "UPDATE developer_vm SET shared_company_ids = ARRAY[CAST(:company AS uuid)]"
    " WHERE metadata->>'placement' = 'council_host' AND revoked_at IS NULL"
)


def upgrade() -> None:
    op.add_column(
        "developer_vm",
        sa.Column(
            "shared_company_ids", ARRAY(UUID(as_uuid=False)), nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    company = os.environ.get("AI_COUNCIL_DEFAULT_COMPANY_ID") or _DEFAULT_COMPANY_ID
    op.execute(sa.text(OPEN_THE_LOCAL_AGENT).bindparams(company=company))


def downgrade() -> None:
    op.drop_column("developer_vm", "shared_company_ids")
