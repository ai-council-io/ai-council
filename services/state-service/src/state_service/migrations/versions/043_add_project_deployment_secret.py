"""project deployment secrets — files and variables handed to the task stand

Revision ID: 043
Revises: 042
Create Date: 2026-07-29

The storage half of "give the worker what a new teammate gets on day one": the
files and variables a project needs to RUN that are deliberately not in its
repository (a gitignored ``.env``, a licence key, a certificate).

One row per item, Fernet-encrypted in ``value_enc`` with the same key list as
``system_config`` / ``forge_credential`` (``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS``),
so one deployment secret still covers every surface.

``target_path`` is deliberately nullable-as-empty for files: a human who does not
know where a file belongs leaves it blank, the item lands in a staging directory
outside the worktree, and the agent records the real path once a run has proved
it. For variables the column is unused — their address is ``name``.

The manifest itself is NOT here: it is plain prose, not a secret, and lives in
``projects.settings``.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "043"
down_revision: str | None = "042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KIND_CHECK = "kind IN ('file', 'variable')"


def upgrade() -> None:
    op.create_table(
        "project_deployment_secret",
        sa.Column(
            "project_id",
            UUID(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        # 'file' → materialised at ``target_path``; 'variable' → exported into
        # the worker's environment under ``name``.
        sa.Column("kind", sa.String(16), primary_key=True),
        # For a variable this is the environment variable name; for a file it is
        # a stable human label, also used as the staging filename.
        sa.Column("name", sa.String(255), primary_key=True),
        # Repo-relative destination for files. Empty = "nobody knows yet" —
        # the item is staged outside the worktree until a run proves a path.
        sa.Column("target_path", sa.String(1024), nullable=False, server_default=""),
        # What this is and how the project uses it. Read by the agent; the main
        # input it has for inferring where an unplaced file belongs.
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("value_enc", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(_KIND_CHECK, name="ck_project_deployment_secret_kind"),
    )
    op.create_index(
        "ix_project_deployment_secret_project_id",
        "project_deployment_secret",
        ["project_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_deployment_secret_project_id",
        table_name="project_deployment_secret",
    )
    op.drop_table("project_deployment_secret")
