"""forge_credential.base_url — the instance that issued the application

Revision ID: 044
Revises: 043
Create Date: 2026-08-08

A GitLab OAuth application exists INSIDE one instance: its ``client_id`` is
issued by that instance and means nothing on another, because the authorize URL
is built as ``<base_url>/oauth/authorize?client_id=<client_id>``. So the two are
one unit.

Until now they were stored apart — ``client_id``/``client_secret`` per user
(ADR-041), ``base_url`` as a single deployment-wide ``system_config`` row. Two
consequences, both observed: an admin editing that one field silently
invalidated every user's application, surfacing only at each user's next
authorize; and nothing could verify that an application belonged to the
configured instance, because the pairing was not representable at all.

This adds the column. The DATA move (decrypt the global row, copy it onto every
gitlab credential, drop the global key) needs the Fernet cipher and therefore
runs as a boot step in ``state_service.main._migrate_global_gitlab_base_url`` —
the same split migration 038 used when it moved ``client_id``/``client_secret``
per-user.

Nullable on purpose: ``provider='github'`` rows have no instance of their own
(App installation model, still deployment-level in ``system_config``), and rows
written before the boot step runs must not be rejected by the database.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "044"
down_revision: str | None = "043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "forge_credential",
        sa.Column("base_url", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("forge_credential", "base_url")
