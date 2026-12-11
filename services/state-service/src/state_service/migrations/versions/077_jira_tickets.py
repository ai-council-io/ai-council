"""Jira as a ticket provider, and the account a credential signs in as

Revision ID: 077
Revises: 076
Create Date: 2026-10-22

* Both provider CHECKs admit ``jira``. The set is ``ai_council_shared.ticket_providers``; a
  migration is frozen history and carries its own literal, and
  ``tests/unit/test_shared/test_ticket_providers_are_one_list.py`` compares the literal of the
  NEWEST migration naming each constraint with the list — so this file carries exactly one
  ``_PROVIDER_CHECK`` assignment.
* ``ticket_credential.account`` — who the secret signs in as, for a tracker that asks for it
  beside the secret: Jira Cloud signs in with the email of an Atlassian account AND an API token
  (Basic ``email:token``). **NOT NULL with an empty default, no backfill:** every row written
  before this one is a Redmine key or a GitHub token, which sign in alone — "" describes them
  truthfully rather than guessing.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "077"
down_revision: str | None = "076"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROVIDER_CHECK = "provider IN ('github', 'jira', 'redmine')"
# What revision 068 wrote, restored by the downgrade.
_BEFORE_JIRA = "provider IN ('github', 'redmine')"

_CONSTRAINTS = (
    ("ticket_credential", "ck_ticket_credential_provider"),
    ("project_ticket_source", "ck_project_ticket_source_provider"),
)


def upgrade() -> None:
    for table, name in _CONSTRAINTS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _PROVIDER_CHECK)
    op.add_column(
        "ticket_credential",
        sa.Column("account", sa.String(320), nullable=False, server_default=""),
    )


def downgrade() -> None:
    # Refuse rather than delete: a Jira credential or binding holds a person's token and their
    # whole import, and a downgrade that erased them would be a data loss nobody asked for.
    bind = op.get_bind()
    held = bind.execute(sa.text(
        "SELECT (SELECT count(*) FROM ticket_credential WHERE provider = 'jira')"
        " + (SELECT count(*) FROM project_ticket_source WHERE provider = 'jira')",
    )).scalar_one()
    if held:
        raise RuntimeError(
            f"cannot downgrade below 077: {held} ticket credential(s)/binding(s) name Jira, "
            "which revision 076 does not know — delete them (Settings → Ticket Sources, and "
            "each project's ticket bindings) first",
        )
    op.drop_column("ticket_credential", "account")
    for table, name in _CONSTRAINTS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _BEFORE_JIRA)
