"""GitHub as a ticket provider, the import horizon, and the indexes a sliced sweep reads by

Revision ID: 068
Revises: 067
Create Date: 2026-09-28

ADR-173 / ADR-174.

* Both provider CHECKs admit ``github``. The set is ``ai_council_shared.ticket_providers``;
  a migration is frozen history and carries its own literal, and
  ``tests/unit/test_shared/test_ticket_providers_are_one_list.py`` compares the literal of
  the NEWEST migration naming each constraint with the list — so this file carries exactly
  one ``_PROVIDER_CHECK`` assignment.
* ``project_ticket_source.import_since`` — the oldest ``updated_on`` a binding imports.
  **NULLABLE, no backfill:** NULL is the whole history, which is exactly what every existing
  binding imported, so the old rows are described truthfully by it rather than guessed at.
* Two ``ticket_record`` indexes for the slices a sweep reads instead of a whole source
  (keycloak/keycloak held 20 544 issues on 2026-09-28): the oldest pending of a binding, and
  the records distilled since an instant.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "068"
down_revision: str | None = "067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROVIDER_CHECK = "provider IN ('github', 'redmine')"
# What revision 042 wrote, restored by the downgrade.
_REDMINE_ONLY = "provider IN ('redmine')"

_CONSTRAINTS = (
    ("ticket_credential", "ck_ticket_credential_provider"),
    ("project_ticket_source", "ck_project_ticket_source_provider"),
)


def upgrade() -> None:
    for table, name in _CONSTRAINTS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _PROVIDER_CHECK)
    op.add_column(
        "project_ticket_source",
        sa.Column("import_since", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_ticket_record_source_status_updated",
        "ticket_record",
        ["source_id", "distill_status", "updated_on"],
    )
    op.create_index(
        "ix_ticket_record_source_distilled_at",
        "ticket_record",
        ["source_id", "last_distilled_at"],
    )


def downgrade() -> None:
    # Refuse rather than delete: a GitHub binding holds a person's token and their whole
    # import, and a downgrade that erased them would be a data loss nobody asked for.
    bind = op.get_bind()
    held = bind.execute(sa.text(
        "SELECT (SELECT count(*) FROM ticket_credential WHERE provider <> 'redmine')"
        " + (SELECT count(*) FROM project_ticket_source WHERE provider <> 'redmine')",
    )).scalar_one()
    if held:
        raise RuntimeError(
            f"cannot downgrade below 068: {held} ticket credential(s)/binding(s) name a "
            "provider revision 067 does not know — delete them (Settings → Ticket Sources, "
            "and each project's ticket bindings) first",
        )
    op.drop_index("ix_ticket_record_source_distilled_at", "ticket_record")
    op.drop_index("ix_ticket_record_source_status_updated", "ticket_record")
    op.drop_column("project_ticket_source", "import_since")
    for table, name in _CONSTRAINTS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, _REDMINE_ONLY)
