"""mcp_tool_call: who named the session, and what kind of run the call belongs to.

Two facts the mcp-server already held on every call and wrote nowhere.

`session_source` — `X-AI-Council-Session-Source`, or `absent` when no bridge sent it. An
unattributed call (empty `session_id`) had one meaning for three causes: no bridge registered
(re-install the hooks), a bridge without its SessionStart marker (start a new session), and a
spawner that did not name its run. Measured 2026-10-21: 3 078 unattributed calls in 30 days, 3 054
of them under one account, and nothing on any panel or in any log said which cause they had
(`knowledge/note/10ed5ceff675491281c442bb4fbff7dd` recorded the gap on 2026-09-09).

`run_kind` — `X-AI-Council-Run-Kind`, declared by whoever starts the client: interactive, chat,
task, job, smoke, or `unknown` for a value outside that set. MCP Live counted all of them as one
population: 59 % of the same window was ticket distillation, so "list_knowledge found nothing
56 %" described the distiller (87 %, expected for a new ticket) and not the people (11 %).

## No backfill, deliberately

The owner's decision (2026-10-21): rows written before this migration stay NULL — "not recorded"
— until the window fills with new ones. A session id's prefix would classify some of them, but
that prefix is one spawner's habit rather than a contract, and the guess would be read as a
measurement.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None

_TABLE = "mcp_tool_call"


def upgrade() -> None:
    # Nullable, no default: NULL means "the producer did not record it", which is the truth for
    # every row already here. Adding a nullable column without a default is a catalogue-only
    # change on PostgreSQL, so the partitioned table is not rewritten.
    op.add_column(_TABLE, sa.Column("session_source", sa.String(length=32), nullable=True))
    op.add_column(_TABLE, sa.Column("run_kind", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column(_TABLE, "run_kind")
    op.drop_column(_TABLE, "session_source")
