"""Add ``container_host`` + ``entrypoints`` columns to ``dev_server`` (Model B preview).

Model B runs each workspace task's app inside an unprivileged sysbox container.
The human preview is served by a VM-host TCP relay forwarding the pooled
``port`` → ``<container_host>:<entrypoint_port>``, so Council's Caddy keeps
dialing ``vm_host:port`` unchanged (the sysbox container IP is private to the
VM's docker network and unreachable from a co-located Council).

Two new nullable columns, echoed from the agent's ``StartDevServerResponse``:

* ``container_host`` — the task container's IP on the VM (the relay target).
  Diagnostic; NULL in host mode.
* ``entrypoints`` — JSON array of the discovered web entry points
  ([{service, port, name, path, primary}]). Opaque text at this layer;
  api-gateway parses it into the UI's per-service map. NULL in host mode.

Both nullable so existing rows + every host-mode row backfill to NULL with no
DML. The status/port CHECK constraints are unchanged — ``port`` is still the
pooled VM-host port the relay binds.

Revision ID: 027
Revises: 026
Create Date: 2026-06-17
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "027"
down_revision: str | None = "026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dev_server",
        sa.Column("container_host", sa.String(64), nullable=True),
    )
    op.add_column(
        "dev_server",
        sa.Column("entrypoints", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dev_server", "entrypoints")
    op.drop_column("dev_server", "container_host")
