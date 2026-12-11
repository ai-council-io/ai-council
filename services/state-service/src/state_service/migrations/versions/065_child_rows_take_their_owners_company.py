"""Give every project- and VM-owned row its owner's company, once (ADR-121).

What this does NOT do, and cannot:

* restore the company a row was written under if its project has since moved to another
  company. That company was never recorded — see below — so such a row is filed under the
  project's CURRENT company. On the local stand ``odoo/northwind`` is one: created in Default
  Company, now in another one.
* touch a row whose owner is gone (a deleted project, a purged VM). There is nothing to resolve
  it from, and its present value is left as it is rather than replaced by another value nobody
  can check. That value is NOT evidence either: on the local stand 2026-09-21 there were 992
  audit rows of 167 deleted projects — 51 written before multi-tenancy (migration 028), when
  the default company was the only one, so their stamp is right; 879 written after it and
  stamped with the default company whatever company their project was in; 62 with none. Which
  company those 879 belonged to is recorded nowhere state-service can read (smoke projects
  alone are created in both companies of that stand), and a single-company installation would
  lose correct values if they were cleared — so they are left, and said to be unknown here.
* anything on downgrade: the values it replaces were the old stamp, not data.

Why it is needed. Until this revision no writer of such a row named a company, and state-service
stamped the DEFAULT company on every empty row at each start. So the stored value carries no
information about the company a row was written under: it is the default one for all of them,
whichever company the project was in — 607 audit rows, 962 analysis jobs and 872 chat messages
of another company's projects on the local stand. The owner's company now is the best evidence
there is, and for every project that never moved it is exactly right. From this revision on the
writers set it themselves at insert time and the startup stamp no longer touches these tables.

An audit row with no project and not about a VM — a platform setting, a user's own credential,
an entity whose project was never recorded — is owned by no tenant and gets no company, which
is also what its writer now stores.

Revision ID: 065
Revises: 064
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger("alembic.runtime.migration")

revision = "065"
down_revision = "064"
branch_labels = None
depends_on = None

#: Tables whose rows belong to a project through a ``uuid`` ``project_id``. Fixed identifiers,
#: so the f-strings below are injection-safe. ``audit_log`` is handled on its own: its
#: ``project_id`` is text and its VM rows resolve through ``entity_id``.
_PROJECT_CHILDREN: tuple[str, ...] = (
    "analysis_jobs",
    "task",
    "conversations",
    "chat_messages",
    "conversation_messages",
    "conversation_artifacts",
)


def _repair(bind: sa.Connection, label: str, update_sql: str, orphan_sql: str) -> None:
    """Run one repair and log what it changed AND what it could not resolve.

    Both numbers are logged even when zero: "0 changed" alone cannot tell a clean table from
    one whose owners all vanished.
    """
    changed = bind.execute(sa.text(update_sql)).rowcount
    orphans = bind.execute(sa.text(orphan_sql)).scalar_one()
    logger.info(
        "065: %s — %d row(s) set to their owner's company; %d row(s) whose owner is gone "
        "left as they were",
        label, changed, orphans,
    )


def upgrade() -> None:
    bind = op.get_bind()

    for table in _PROJECT_CHILDREN:
        _repair(
            bind,
            table,
            f"UPDATE {table} AS child SET company_id = p.company_id "  # noqa: S608 — fixed identifiers
            "FROM projects AS p WHERE p.id = child.project_id "
            "AND child.company_id IS DISTINCT FROM p.company_id",
            f"SELECT count(*) FROM {table} AS child WHERE NOT EXISTS "  # noqa: S608 — fixed identifiers
            "(SELECT 1 FROM projects AS p WHERE p.id = child.project_id)",
        )

    _repair(
        bind,
        "audit_log (project rows)",
        "UPDATE audit_log AS a SET company_id = p.company_id FROM projects AS p "
        "WHERE a.project_id IS NOT NULL AND p.id::text = a.project_id "
        "AND a.company_id IS DISTINCT FROM p.company_id",
        "SELECT count(*) FROM audit_log AS a WHERE a.project_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM projects AS p WHERE p.id::text = a.project_id)",
    )
    _repair(
        bind,
        "audit_log (VM rows)",
        "UPDATE audit_log AS a SET company_id = v.company_id FROM developer_vm AS v "
        "WHERE a.project_id IS NULL AND a.entity_type = 'developer_vm' "
        "AND v.id::text = a.entity_id AND a.company_id IS DISTINCT FROM v.company_id",
        "SELECT count(*) FROM audit_log AS a WHERE a.project_id IS NULL "
        "AND a.entity_type = 'developer_vm' AND NOT EXISTS "
        "(SELECT 1 FROM developer_vm AS v WHERE v.id::text = a.entity_id)",
    )
    _repair(
        bind,
        "vm_agent_token",
        "UPDATE vm_agent_token AS t SET company_id = v.company_id FROM developer_vm AS v "
        "WHERE v.id = t.vm_id AND t.company_id IS DISTINCT FROM v.company_id",
        "SELECT count(*) FROM vm_agent_token AS t WHERE NOT EXISTS "
        "(SELECT 1 FROM developer_vm AS v WHERE v.id = t.vm_id)",
    )

    unowned = bind.execute(
        sa.text(
            "UPDATE audit_log SET company_id = NULL WHERE project_id IS NULL "
            "AND entity_type <> 'developer_vm' AND company_id IS NOT NULL",
        ),
    ).rowcount
    logger.info(
        "065: audit_log (rows owned by no tenant) — %d row(s) cleared of the default-company "
        "stamp",
        unowned,
    )


def downgrade() -> None:
    # Nothing to restore: the values replaced by upgrade() were the startup stamp, not data a
    # writer had chosen, and re-stamping them would reintroduce the defect this fixes.
    pass
