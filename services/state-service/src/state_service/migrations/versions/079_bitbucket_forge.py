"""Bitbucket as a forge: admit it wherever a provider is checked (ADR-213)

Revision ID: 079
Revises: 078
Create Date: 2026-10-22

Bitbucket enters ``ai_council_shared.forge_providers.FORGE_PROVIDERS`` (both editions, one
provider — the edition is read from the instance's address and never stored), so the four
CHECKs that admit a forge must admit it: a repository's provider, the user's credential row,
the user's token row and the OAuth state nonce. ``ck_forge_installation_provider`` is left as
it is: installation rows belong to the GitHub App flow alone.

From this migration on, a migration that rewrites a provider CHECK states the sets it leaves
in force as ``PROVIDER_CHECKS`` — a frozen literal, because a migration is history and must
not follow the list as it changes. ``tests/unit/test_shared/test_forge_providers_are_one_list.py``
reads the newest migration naming each constraint and compares its set with the list.

The downgrade removes what the narrower CHECKs cannot hold — every Bitbucket nonce, token,
credential and repository row — and then narrows them back. A Bitbucket repository that a
project still references makes the delete fail loudly rather than leave a project pointing
at nothing.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "079"
down_revision: str | None = "078"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: What each constraint admits after this migration.
PROVIDER_CHECKS = {
    "ck_repositories_provider": "provider IN ('bitbucket', 'github', 'gitlab', 'local')",
    "ck_forge_credential_provider": "provider IN ('bitbucket', 'github', 'gitlab')",
    "ck_user_oauth_token_provider": "provider IN ('bitbucket', 'github', 'gitlab', 'google_drive')",
    "ck_oauth_state_provider": "provider IN ('bitbucket', 'github', 'gitlab', 'google_drive')",
}

#: What they admitted before it (migrations 007, 033 and 039).
_BEFORE = {
    "ck_repositories_provider": "provider IN ('gitlab', 'github', 'local')",
    "ck_forge_credential_provider": "provider IN ('gitlab', 'github')",
    "ck_user_oauth_token_provider": "provider IN ('gitlab', 'github', 'google_drive')",
    "ck_oauth_state_provider": "provider IN ('gitlab', 'github', 'google_drive')",
}

#: The table each constraint lives on, in the order the downgrade empties them of Bitbucket.
_TABLES = {
    "ck_oauth_state_provider": "oauth_state",
    "ck_user_oauth_token_provider": "user_oauth_token",
    "ck_forge_credential_provider": "forge_credential",
    "ck_repositories_provider": "repositories",
}


def upgrade() -> None:
    for name, table in _TABLES.items():
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, PROVIDER_CHECKS[name])


def downgrade() -> None:
    for name, table in _TABLES.items():
        op.execute(f"DELETE FROM {table} WHERE provider = 'bitbucket'")  # noqa: S608 — fixed names
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _BEFORE[name])
