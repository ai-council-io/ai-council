"""How a person connects a forge, and the account a token signs in as (ADR-213)

Revision ID: 078
Revises: 077
Create Date: 2026-10-22

* ``forge_credential.auth_method`` — ``oauth_app`` (the person's own OAuth application:
  ``client_id`` and ``client_secret_enc`` set) or ``personal_token`` (a token the person pasted,
  stored in ``user_oauth_token`` beside it; the row then carries only the instance). **NOT NULL
  with ``oauth_app`` as the default, no backfill:** every row written before this one is an
  OAuth application, so the default describes them truthfully. The set is
  ``ai_council_shared.forge_providers.CREDENTIAL_AUTH_METHODS``; a migration is frozen history
  and carries its own literal, which
  ``tests/unit/test_shared/test_forge_providers_are_one_list.py`` compares with the list.
* ``client_id`` and ``client_secret_enc`` become nullable, and a CHECK keeps an ``oauth_app``
  row whole: the pair is required exactly when the person connects through an application.
* ``user_oauth_token.account_username`` — the account the forge says a token belongs to
  (Bitbucket Data Center answers it in ``X-AUSERNAME``; git needs it as the push username).
  Nullable: no token written before this one was asked.

The downgrade removes the pasted-token connections — the old schema cannot hold a credential
row without an application — together with their token rows, then restores the columns.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "078"
down_revision: str | None = "077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_AUTH_METHOD_CHECK = "auth_method IN ('oauth_app', 'personal_token')"
_APPLICATION_IS_WHOLE = (
    "auth_method <> 'oauth_app' OR (client_id IS NOT NULL AND client_secret_enc IS NOT NULL)"
)


def upgrade() -> None:
    op.add_column(
        "forge_credential",
        sa.Column(
            "auth_method", sa.String(length=32), nullable=False, server_default="oauth_app",
        ),
    )
    op.create_check_constraint(
        "ck_forge_credential_auth_method", "forge_credential", _AUTH_METHOD_CHECK,
    )
    op.alter_column("forge_credential", "client_id", existing_type=sa.String(255), nullable=True)
    op.alter_column(
        "forge_credential", "client_secret_enc", existing_type=sa.LargeBinary(), nullable=True,
    )
    op.create_check_constraint(
        "ck_forge_credential_application_is_whole", "forge_credential", _APPLICATION_IS_WHOLE,
    )
    op.add_column(
        "user_oauth_token",
        sa.Column("account_username", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM user_oauth_token t USING forge_credential c "
        "WHERE t.user_id = c.user_id AND t.provider = c.provider "
        "AND c.auth_method = 'personal_token'",
    )
    op.execute("DELETE FROM forge_credential WHERE auth_method = 'personal_token'")
    op.drop_column("user_oauth_token", "account_username")
    op.drop_constraint(
        "ck_forge_credential_application_is_whole", "forge_credential", type_="check",
    )
    op.alter_column(
        "forge_credential", "client_secret_enc", existing_type=sa.LargeBinary(), nullable=False,
    )
    op.alter_column("forge_credential", "client_id", existing_type=sa.String(255), nullable=False)
    op.drop_constraint("ck_forge_credential_auth_method", "forge_credential", type_="check")
    op.drop_column("forge_credential", "auth_method")
