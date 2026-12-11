"""What a branch sweep repaired and what it declined to conclude (ADR-167).

Production 2026-09-25: 20 live knowledge entries of one project were invisible to every reader.
Their branches had passed through ``deleted`` — the sweep had read a clone whose batched mirror
(ADR-115) had not fetched them yet — and came back under a new incarnation that no longer
admitted the anchors written before. Nothing in the product said any of it happened.

Four counters, each the pass's own answer to a question an administrator now has:

``anchors_readmitted``
    anchors moved back onto their branch's current incarnation because git proved their commit
    is still on the branch's line;
``anchors_undecided``
    stale anchors the pass could not decide (no commit yet, or git could not answer) — they stay
    hidden, and this is where their number is;
``deletions_deferred``
    branches the clone did not show that were NOT marked deleted, because the mirror could not
    vouch that they were gone;
``content_merges_unchecked``
    content-merge checks (source branch -> target) the pass left undecided because its merge
    phase ran out of time or git could not diff a commit (ADR-168) — squash edges that wait.

**NULLABLE, no default, no backfill.** A row written before this migration never measured any of
the four, and a zero there would claim "checked, nothing to report" — the defect the
``refused_tools`` journal shipped with and caught on its first live load (104 unmeasured rows
read as healthy). ``NULL`` is "not measured then"; the screen shows it as such.

Revision ID: 067
Revises: 066
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "067"
down_revision = "066"
branch_labels = None
depends_on = None

_COUNTERS = (
    "anchors_readmitted",
    "anchors_undecided",
    "deletions_deferred",
    "content_merges_unchecked",
)


def upgrade() -> None:
    for name in _COUNTERS:
        op.add_column("branch_sync_run", sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    for name in reversed(_COUNTERS):
        op.drop_column("branch_sync_run", name)
