"""The login a pasted forge token is presented with (ADR-213)

Revision ID: 080
Revises: 079
Create Date: 2026-10-22

``user_oauth_token.token_login`` — the name a pasted token goes with when the forge wants one
beside the token: Bitbucket Cloud authenticates an API token as HTTP Basic with the person's
Atlassian account email (documented by Atlassian; not measured — no live Bitbucket here).
Nullable: an OAuth token is presented alone, and so is a Bitbucket Data Center HTTP access
token. Not ``account_username``, which is the account the forge NAMES when asked — on
Bitbucket Cloud a nickname, not the email the request is signed with.

The downgrade drops the column. Every Bitbucket Cloud token connection made since is then
unusable, and says so on its next request (Bitbucket refuses it, the person is asked to paste
a token again) — nothing else reads the column.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "080"
down_revision: str | None = "079"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user_oauth_token", sa.Column("token_login", sa.String(length=320), nullable=True))


def downgrade() -> None:
    op.drop_column("user_oauth_token", "token_login")
