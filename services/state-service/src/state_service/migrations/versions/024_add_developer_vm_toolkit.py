"""Add toolkit-version tracking columns to ``developer_vm`` (T-VMU).

Foundation for remote council-agent toolkit updates from the Developer
VMs UI.  Today the cluster has NO record of which toolkit version each
VM runs: ``AgentHello.agent_version`` is received by agent-gateway and
discarded.  These columns close that gap so the UI can show
current-vs-latest and drive an "update available" badge + Update button.

Columns
=======

``installed_bundle_id`` (VARCHAR 64, NULL)
    Content-derived bundle id the agent reports on every AgentHello —
    ``b`` + 12 hex of sha256 over the wheel set.  This is the EXACT
    identity compared against the latest manifest's ``bundle_id``.  We
    deliberately compare on a content hash, not the PEP-427 semver
    (hardcoded ``0.1.0`` across all three wheels and useless for "is
    this VM behind?").

``agent_version`` (VARCHAR 128, NULL)
    Human/git display string (e.g. ``v0.4.1-7-g1a2b3c4 (b3f9a1c2e004)``).
    Cosmetic — comparison is on ``installed_bundle_id``.

``update_status`` (VARCHAR 32, NULL)
    Lifecycle of the most recent remote update: ``updating`` /
    ``succeeded`` / ``failed`` / ``rolled_back`` / ``timed_out`` /
    ``dispatch_failed``.  Owned by ``UpdateToolkitWorkflow`` +
    the agent's reported result.

``update_error`` (TEXT, NULL)
    Human-readable failure reason for a non-success terminal state,
    surfaced in the UI tooltip.

``requested_bundle_id`` (VARCHAR 64, NULL)
    Bundle id the in-flight / most-recent update targeted — lets the UI
    show "updating to X" and, on rollback, "tried X, reverted to Y".

``toolkit_updated_at`` (TIMESTAMPTZ, NULL)
    Wall-clock of the last terminal update outcome.

Why nullable / no CHECK
=======================

Existing rows backfill to NULL — no DML.  No CHECK on ``update_status``:
the valid set is owned by the orchestrator workflow (it churns as the
state machine evolves), matching the ``metadata`` JSONB philosophy
already documented on this table — schema-churn on agent/workflow side
must not require a migration.

Revision ID: 024
Revises: 023
Create Date: 2026-05-31
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "024"
down_revision: str | None = "023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "developer_vm",
        sa.Column("installed_bundle_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "developer_vm",
        sa.Column("agent_version", sa.String(128), nullable=True),
    )
    op.add_column(
        "developer_vm",
        sa.Column("update_status", sa.String(32), nullable=True),
    )
    op.add_column(
        "developer_vm",
        sa.Column("update_error", sa.Text(), nullable=True),
    )
    op.add_column(
        "developer_vm",
        sa.Column("requested_bundle_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "developer_vm",
        sa.Column("toolkit_updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("developer_vm", "toolkit_updated_at")
    op.drop_column("developer_vm", "requested_bundle_id")
    op.drop_column("developer_vm", "update_error")
    op.drop_column("developer_vm", "update_status")
    op.drop_column("developer_vm", "agent_version")
    op.drop_column("developer_vm", "installed_bundle_id")
