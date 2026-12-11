"""Add ``task`` table for workspace per-task lifecycle (T4.1, ADR-025).

Each row represents one developer-scoped unit of work: a physically isolated
git clone on the developer's VM plus the AI-agent session attached to it.
Fields match the P4 roadmap sketch; the status vocabulary extends ADR-025's
canonical state machine with ``submitted`` — the post-push / pre-merge phase
explicitly used by P8.5 (Create MR UI flips task to ``submitted``) and
T1.9 (``task_mr_poll`` filters rows by ``status='submitted'``).

State machine (ADR-025 §Task lifecycle + roadmap P8.5 extension):

    created ──CloneRepo──▶ analyzing ──hot analysis──▶ active
                                                        │
                                      ┌─────────────────┼──── user abandon ──▶ abandoned ──▶ deleted
                                      │                 │
                                      ▼                 ▼
                                submitted  ──MR merged──▶ completed ──user confirms──▶ archived

Rationale for the column shape:

* ``vm_id`` is ``NULL``-able — a task can be scheduled while its target VM
  has gone offline; the lifecycle workflow stalls in ``created`` rather than
  failing outright.
* ``base_commit`` starts ``NULL`` because the SHA is only known after
  ``council-agent.CloneRepo`` resolves the branch tip on the VM.
* ``stand_path`` (VM-local filesystem path like ``/var/lib/council-agent/dev/task-<uuid>``)
  likewise lands after clone; Council never owns this path, only records it.
* ``status`` uses ``VARCHAR(32) + CHECK`` — same evolvability trade-off as
  migrations 007/008/010: CHECK vocab can be expanded in-place, Postgres
  ENUM values require scary ``ALTER TYPE`` dances.
* ``backend_config`` is opaque JSONB — provider/model/budget settings that
  the runner reads (ADR-026 §4). Schema churn on the vendor side shouldn't
  cost a migration.

FK semantics:

* ``user_id``  → ``users.id``         ON DELETE CASCADE (delete user → delete tasks)
* ``project_id`` → ``projects.id``   ON DELETE CASCADE (delete project → delete tasks)
* ``vm_id``    → ``developer_vm.id`` ON DELETE SET NULL (keep task row as an
  audit shell if its VM was hard-deleted; normally VMs are revoked, not
  deleted, so this path is defensive).

Indexes cover the three common query shapes: dashboard list per user,
project-scoped listing, and the ``task_mr_poll`` workflow's
``WHERE status='submitted'`` filter (T1.9).

Revision ID: 011
Revises: 010
Create Date: 2026-04-24

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "011"
down_revision: str | None = "010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_STATUS_CHECK = (
    "status IN ("
    "'created', 'analyzing', 'active', 'submitted', "
    "'completed', 'abandoned', 'archived', 'deleted'"
    ")"
)


def upgrade() -> None:
    op.create_table(
        "task",
        sa.Column("id", UUID(as_uuid=False), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Nullable: a task can exist before its VM is selected/attached, or
        # outlive the VM row if the VM was hard-deleted (defensive; normally
        # VMs are revoked, not deleted).
        sa.Column(
            "vm_id",
            UUID(as_uuid=False),
            sa.ForeignKey("developer_vm.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # Branch the task works on (may or may not exist remotely at create
        # time — CloneRepo decides whether to create or check out).
        sa.Column("branch", sa.String(255), nullable=False),
        # SHA of the branch tip at clone time. NULL until CloneRepo completes
        # (length 64 accommodates both SHA-1 hex and future SHA-256).
        sa.Column("base_commit", sa.String(64), nullable=True),
        # Absolute path on the VM where the task clone lives, e.g.
        # ``/var/lib/council-agent/dev/task-<uuid>``. NULL until CloneRepo.
        sa.Column("stand_path", sa.String(1024), nullable=True),
        # Lifecycle state. Default ``created`` — the row is usable the moment
        # it is inserted, before any orchestrator action runs.
        sa.Column(
            "status",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'created'"),
        ),
        # Runner-specific opaque config (provider, model, budget caps, etc.).
        sa.Column(
            "backend_config",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(_STATUS_CHECK, name="ck_task_status"),
    )
    op.create_index("ix_task_user_id", "task", ["user_id"])
    op.create_index("ix_task_project_id", "task", ["project_id"])
    op.create_index("ix_task_vm_id", "task", ["vm_id"])
    # Backs the `task_mr_poll` sweep (T1.9) and other status-filtered scans.
    op.create_index("ix_task_status", "task", ["status"])


def downgrade() -> None:
    op.drop_index("ix_task_status", table_name="task")
    op.drop_index("ix_task_vm_id", table_name="task")
    op.drop_index("ix_task_project_id", table_name="task")
    op.drop_index("ix_task_user_id", table_name="task")
    op.drop_table("task")
