"""Add ``dev_server`` table for P10 Dev server preview registry (T10.4.b, ADR-025).

Council-side durable registry mirroring the council-agent's in-memory
``DevServerRegistry`` (T10.4.a).  One row per (task → live or recently-
terminated dev server); reconciliation happens via T10.4.c orchestrator
activity polling ``GetDevServerStatus`` against the agent.

Schema choices
==============

* **task_id PK** — at most one dev server per task at a time.  The agent
  already enforces this in its registry (duplicate Start → error); the
  PK makes the same invariant visible at the SQL layer.

* **NO preview_url column** — composed at-read-time in api-gateway/UI
  from ``AI_COUNCIL_PREVIEW_DOMAIN`` env + task_id.  Storing it would
  create stale-row risk on operator domain change AND is purely
  derived data.  See T10.4 sub-block design entry in
  ``knowledge/note/5754a4a15357402e9485bba534172233`` for context.

* **status vocabulary**: ``starting`` (T10.4.c just dispatched
  StartDevServer to the agent + waiting on bind-verification window),
  ``running`` (agent confirmed bind + Caddy route registered),
  ``stopped`` (clean Stop call), ``crashed`` (non-zero exit / agent
  restart / Stop-timeout).  Matches T10.4.a ``DevServerStatus`` proto
  enum minus the ``NOT_FOUND`` value (which is a transient agent-side
  reply, never persisted).  ``CHECK`` over ENUM for the same
  evolvability reason migrations 010/012 cite.

* **port range** enforced server-side via ``CHECK`` (1024..65535).
  Defence-in-depth: T10.4.a handler rejects out-of-range ports + the
  orchestrator pool only picks from a safe range, so this CHECK
  catches a hand-edited row or a future bug in either layer.

* **exit_code + error_message NULL-able**.  Populated only when
  ``status in ('stopped', 'crashed')``.  ``error_message`` is the
  agent's subprocess exit reason or the activity-side failure
  description; surfaced to the operator in the UI's Dev Server tab.

* **vm_id NOT NULL + FK ondelete=CASCADE** — a dev server cannot
  outlive its VM.  Symmetric with the agent's in-memory model
  (DevServerRegistry lives inside the agent process; agent dies →
  registry dies).  CASCADE matches ``task.vm_id`` ON DELETE SET NULL?
  No — for ``dev_server`` we want hard cascade because a VM that's
  hard-deleted definitionally has no live processes.

* **started_at + updated_at**: ``started_at`` is the agent-side spawn
  time (caller passes via Register), pinned for "running for 1h 24m"
  display.  ``updated_at`` tracks the last status flip.

Index choices
=============

* ``ix_dev_server_status`` — backs the T10.4.c reconciliation sweep
  (filter on ``status IN ('starting', 'running')`` to find rows
  needing a GetStatus poll).
* ``ix_dev_server_vm_id`` — backs the per-VM listing (UI "Dev servers
  on this VM" or shutdown sweep when a VM is revoked).
* No index on ``task_id`` — that's the PK, already indexed.

Revision ID: 020
Revises: 019
Create Date: 2026-05-25
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as sa_pg

# revision identifiers, used by Alembic.
revision: str = "020"
down_revision: str | None = "019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_STATUS_VALUES = ("'starting'", "'running'", "'stopped'", "'crashed'")
_STATUS_CHECK = f"status IN ({', '.join(_STATUS_VALUES)})"
# IANA port range minus privileged ports (council-agent runs unprivileged
# and would fail to bind <1024 anyway; explicit reject + match T10.4.a).
_PORT_CHECK = "port BETWEEN 1024 AND 65535"


def upgrade() -> None:
    op.create_table(
        "dev_server",
        sa.Column(
            "task_id",
            sa_pg.UUID(as_uuid=False),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "vm_id",
            sa_pg.UUID(as_uuid=False),
            sa.ForeignKey("developer_vm.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("port", sa.Integer, nullable=False),
        # Agent-side PID is a 32-bit int on Linux (PID max default 2^22,
        # config-extendable to 2^31). Storing as Integer is more than enough.
        sa.Column("pid", sa.Integer, nullable=False),
        sa.Column(
            "status",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'starting'"),
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column("exit_code", sa.Integer, nullable=True),
        sa.Column("error_message", sa.String(1024), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(_STATUS_CHECK, name="ck_dev_server_status"),
        sa.CheckConstraint(_PORT_CHECK, name="ck_dev_server_port"),
    )
    op.create_index(
        "ix_dev_server_status", "dev_server", ["status"],
    )
    op.create_index(
        "ix_dev_server_vm_id", "dev_server", ["vm_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_dev_server_vm_id", table_name="dev_server")
    op.drop_index("ix_dev_server_status", table_name="dev_server")
    op.drop_table("dev_server")
