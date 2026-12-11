"""An agent's own account of what it could not do.

The ACTIVE half of the impediment signal. `refused_tools` (migration 058) is what
the RUNNER observed — a tool the agent reached for and did not get. That proves an
attempt and is silent about two things the operator needs: WHY the agent wanted it,
and WHAT it did instead. Only the agent can say either, so this table holds
sentences it wrote through the `report_impediment` MCP tool.

**Why a table rather than a column on the ingest journals.** The journals have one
row per RUN of a host job, and a report has neither of those properties: an
interactive session has no ingest run, a job may want to complain twice, and a
complaint about being unable to resolve a project cannot be keyed on the project.
Bolting it onto a journal row would have made the reachable population exactly the
one that needs it least.

**Every text column is NOT NULL with an empty default, and that is deliberate here**
— the opposite of `refused_tools`, for a reason worth stating so the two do not look
inconsistent. There, NULL distinguished "the runner did not look" from "the runner
looked and saw nothing", and the panel's denominator depends on telling those apart.
Here a row exists only because an agent chose to write it: there is no unmeasured
population, so an empty string is an agent that left a field blank, which is a fact
about the report rather than about whether anyone measured.

`project_id` carries no foreign key ON PURPOSE. A report whose project cannot be
resolved is the most valuable kind — it is the one where the agent could not reach
the thing it needed — and an FK would reject exactly that row.

Revision ID: 059
Revises: 058
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "059"
down_revision = "058"
branch_labels = None
depends_on = None

_TABLE = "agent_impediment_report"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        # Who is speaking. Free text: a host job knows its own name, an
        # interactive session knows its id, and neither is a closed vocabulary.
        sa.Column("reported_by", sa.String(255), nullable=False, server_default=""),
        sa.Column("project_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("subject", sa.String(512), nullable=False, server_default=""),
        sa.Column("could_not", sa.Text(), nullable=False, server_default=""),
        sa.Column("worked_around", sa.Text(), nullable=False, server_default=""),
        sa.Column("would_unblock", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "reported_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    # The one read is the admin panel, which asks for the most recent reports and
    # merges them with two journals ordered the same way. Same reasoning as the
    # journals' own `started_at` index, and the same reason there is no index on
    # anything else: nothing queries this table by project or by author yet, and
    # an index nobody reads costs every write.
    op.create_index(
        f"ix_{_TABLE}_reported_at", _TABLE, ["reported_at"],
    )


def downgrade() -> None:
    op.drop_index(f"ix_{_TABLE}_reported_at", table_name=_TABLE)
    op.drop_table(_TABLE)
